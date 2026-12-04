"""AuditLogRepository (US-1.5): append-only surface, canonical digests, and Postgres persistence.

Integration tests use the `db_session` fixture (real Postgres, per-test outer transaction that
is always rolled back). All payloads are synthetic; no PHI.
"""

import hashlib
import inspect
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog
from app.repositories import AuditLogRepository, compute_payload_sha256, verify_entry
from evals.helpers import stepping_clock

STUDY_UUID = uuid.UUID("2b0f4c1e-6a3d-4c8e-9f11-0a1b2c3d4e5f")
SYNCED_AT = datetime(2026, 11, 20, 8, 30, 0, 123456, tzinfo=UTC)


def _payload() -> dict[str, Any]:
    return {
        "nct_id": "NCT09990001",
        "study_id": STUDY_UUID,
        "synced_at": SYNCED_AT,
        "overall_status": "RECRUITING",
        "conditions": ["Breast Cancer", "HER2-positive Breast Cancer"],
        "eligibility": {"min_age_years": 18, "max_age_years": 75, "sex": "FEMALE"},
    }


def _same_payload_reordered() -> dict[str, Any]:
    return {
        "eligibility": {"sex": "FEMALE", "max_age_years": 75, "min_age_years": 18},
        "conditions": ["Breast Cancer", "HER2-positive Breast Cancer"],
        "overall_status": "RECRUITING",
        "synced_at": SYNCED_AT,
        "study_id": STUDY_UUID,
        "nct_id": "NCT09990001",
    }


async def _log(repository: AuditLogRepository, **overrides: Any) -> AuditLog:
    fields: dict[str, Any] = {
        "entity_type": "STUDY",
        "entity_id": "NCT09990001",
        "action": "STUDY_INGESTED",
        "actor_id": "system",
        "actor_role": "INGESTION_SERVICE",
        "payload_snapshot": _payload(),
        "reason_for_change": "Scheduled ClinicalTrials.gov sync",
    }
    return await repository.log_event(**(fields | overrides))


# --- Append-only contract ---------------------------------------------------------------------


def test_repository_exposes_only_append_and_read() -> None:
    public_methods = {
        name
        for name, member in inspect.getmembers(AuditLogRepository, inspect.isfunction)
        if not name.startswith("_")
    }
    mutating = {
        name
        for name in public_methods
        if name.startswith(("update", "delete", "remove", "upsert", "save", "set", "patch"))
    }

    assert not mutating, f"Audit ledger must be append-only; found mutators: {mutating}"
    assert public_methods == {"log_event", "list_events", "latest_event", "get_event"}


# --- Canonical JSON digest --------------------------------------------------------------------


def test_digest_is_independent_of_key_order_including_nested_uuid_and_datetime() -> None:
    assert list(_payload()) != list(_same_payload_reordered())  # genuinely different order

    assert compute_payload_sha256(_payload()) == compute_payload_sha256(_same_payload_reordered())


def test_digest_is_lowercase_64_char_hex_of_the_documented_canonical_form() -> None:
    digest = compute_payload_sha256({"b": 1, "a": "x"})

    assert digest == hashlib.sha256(b'{"a":"x","b":1}').hexdigest()
    assert len(digest) == 64
    assert digest == digest.lower()
    int(digest, 16)  # valid hex


def _with(path: tuple[str, ...], value: Any) -> dict[str, Any]:
    payload = _payload()
    target = payload
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return payload


def _renamed_key() -> dict[str, Any]:
    payload = _payload()
    payload["nct_ID"] = payload.pop("nct_id")
    return payload


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param(_with(("nct_id",), "NCT09990002"), id="one-character"),
        pytest.param(_with(("eligibility", "max_age_years"), 76), id="nested-value"),
        pytest.param(_with(("eligibility", "min_age_years"), "18"), id="int-to-string"),
        pytest.param(_with(("study_id",), uuid.uuid4()), id="uuid"),
        pytest.param(
            _with(("synced_at",), SYNCED_AT + timedelta(microseconds=1)), id="datetime-1us"
        ),
        pytest.param(
            _with(("conditions",), ["HER2-positive Breast Cancer", "Breast Cancer"]),
            id="list-order",
        ),
        pytest.param(_renamed_key(), id="renamed-key"),
    ],
)
def test_any_change_produces_a_distinct_digest(changed: dict[str, Any]) -> None:
    assert compute_payload_sha256(changed) != compute_payload_sha256(_payload())


# --- PostgreSQL persistence -------------------------------------------------------------------


async def test_log_event_flushes_row_with_generated_id_and_utc_timestamp(
    db_session: AsyncSession,
) -> None:
    entry = await _log(AuditLogRepository(db_session))

    assert isinstance(entry.id, uuid.UUID)
    # Populated by INSERT ... RETURNING at flush; accessing it must not need a lazy load.
    assert entry.recorded_at_utc.tzinfo is not None
    assert entry.recorded_at_utc.utcoffset() == timedelta(0)
    assert abs(datetime.now(UTC) - entry.recorded_at_utc) < timedelta(minutes=1)
    assert (entry.entity_type, entry.entity_id, entry.action) == (
        "STUDY",
        "NCT09990001",
        "STUDY_INGESTED",
    )
    assert (entry.actor_id, entry.actor_role) == ("system", "INGESTION_SERVICE")
    assert entry.reason_for_change == "Scheduled ClinicalTrials.gov sync"
    assert (entry.digest_version, verify_entry(entry)) == (2, True)
    assert isinstance(entry.sequence, int)  # assigned by Postgres, fetched at flush
    assert db_session.in_transaction()  # the repository flushed but did not commit


async def test_snapshot_is_stored_as_verifiable_jsonb(db_session: AsyncSession) -> None:
    entry = await _log(AuditLogRepository(db_session))

    row = (
        await db_session.execute(
            text(
                "SELECT jsonb_typeof(payload_snapshot) AS kind, "
                "payload_snapshot #>> '{eligibility,sex}' AS sex, "
                "payload_snapshot ->> 'study_id' AS study_id, "
                "payload_snapshot ->> 'synced_at' AS synced_at, "
                "payload_snapshot AS snapshot, payload_sha256 "
                "FROM audit_logs WHERE id = :id"
            ),
            {"id": entry.id},
        )
    ).one()

    assert row.kind == "object"
    assert row.sex == "FEMALE"
    assert row.study_id == str(STUDY_UUID)
    assert row.synced_at == str(SYNCED_AT)
    # Tamper evidence: re-hashing what Postgres holds reproduces the recorded digest.
    stored = await db_session.scalar(
        select(AuditLog).where(AuditLog.id == entry.id).execution_options(populate_existing=True)
    )
    assert stored is not None and verify_entry(stored)


async def test_uncommitted_event_is_discarded_on_rollback(db_session: AsyncSession) -> None:
    await _log(AuditLogRepository(db_session), entity_id="NCT09990003")

    await db_session.rollback()

    count = await db_session.execute(
        text("SELECT count(*) FROM audit_logs WHERE entity_id = :entity_id"),
        {"entity_id": "NCT09990003"},
    )
    assert count.scalar_one() == 0


async def test_reason_for_change_is_optional(db_session: AsyncSession) -> None:
    repository = AuditLogRepository(db_session)

    entry = await repository.log_event(
        entity_type="PATIENT",
        entity_id="SYNTH-PT-0001",
        action="COHORT_SCREENING",
        actor_id="coordinator-7",
        actor_role="CLINICAL_COORDINATOR",
        payload_snapshot={"screened_nct_id": "NCT09990001"},
    )

    stored = await db_session.execute(
        text("SELECT reason_for_change FROM audit_logs WHERE id = :id"), {"id": entry.id}
    )
    assert stored.scalar_one() is None


# --- list_events --------------------------------------------------------------------------------

T0 = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


@pytest.fixture
async def ledger(db_session: AsyncSession) -> AuditLogRepository:
    """Four events with distinct, known timestamps (newest last in this list)."""
    repository = AuditLogRepository(db_session, clock=stepping_clock(T0))
    arranged = [
        ("Study", "NCT09990001", "STUDY_INGESTED"),
        ("Study", "NCT09990002", "STUDY_INGESTED"),
        ("Patient", "SYNTH-PT-0001", "COHORT_SCREENING"),
        ("Study", "NCT09990001", "HUMAN_IN_THE_LOOP_SIGNOFF"),
    ]
    for entity_type, entity_id, action in arranged:
        await _log(repository, entity_type=entity_type, entity_id=entity_id, action=action)
    await db_session.commit()
    return repository


def _keys(entries: list[AuditLog]) -> list[tuple[str, str]]:
    return [(e.entity_id, e.action) for e in entries]


async def test_list_events_returns_newest_first(ledger: AuditLogRepository) -> None:
    entries, total = await ledger.list_events()

    assert total == 4
    assert _keys(entries) == [
        ("NCT09990001", "HUMAN_IN_THE_LOOP_SIGNOFF"),
        ("SYNTH-PT-0001", "COHORT_SCREENING"),
        ("NCT09990002", "STUDY_INGESTED"),
        ("NCT09990001", "STUDY_INGESTED"),
    ]


async def test_list_events_breaks_timestamp_ties_newest_written_first(
    db_session: AsyncSession,
) -> None:
    repository = AuditLogRepository(db_session, clock=lambda: T0)
    # Five entries: a fallback to random-UUID order would pass by chance only 1 time in 120.
    written = [f"NCT0999000{n}" for n in range(1, 6)]
    for entity_id in written:
        await _log(repository, entity_id=entity_id)
    await db_session.commit()

    entries, _ = await repository.list_events()

    assert [e.entity_id for e in entries] == written[::-1]


async def test_entries_in_one_transaction_get_their_own_time_in_written_order(
    db_session: AsyncSession,
) -> None:
    # Postgres now() would give both the transaction's start time; the application clock does not.
    repository = AuditLogRepository(db_session)
    first = await _log(repository, entity_id="NCT09990001")
    second = await _log(repository, entity_id="NCT09990002")

    assert first.recorded_at_utc < second.recorded_at_utc
    assert first.sequence < second.sequence


async def test_naive_clock_is_rejected(db_session: AsyncSession) -> None:
    repository = AuditLogRepository(db_session, clock=lambda: datetime(2026, 11, 20, 9, 0))

    with pytest.raises(ValueError, match="timezone-aware"):
        await _log(repository)


# --- Database-level immutability ----------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_logs SET actor_id = 'someone-else' WHERE id = :id",
        "DELETE FROM audit_logs WHERE id = :id",
        # CASCADE, because trial_matches references audit_logs (migration 0008): a plain
        # TRUNCATE is refused by that foreign key before the trigger runs, which would no
        # longer prove the trigger works. With CASCADE, only the trigger stands in the way.
        "TRUNCATE audit_logs CASCADE",
    ],
    ids=["update", "delete", "truncate"],
)
async def test_database_rejects_changing_written_entries(
    db_session: AsyncSession, statement: str
) -> None:
    entry = await _log(AuditLogRepository(db_session))
    await db_session.commit()
    params = {"id": entry.id} if ":id" in statement else {}

    with pytest.raises(DBAPIError, match="append-only"):
        async with db_session.begin_nested():
            await db_session.execute(text(statement), params)

    stored = await db_session.execute(
        text("SELECT actor_id FROM audit_logs WHERE id = :id"), {"id": entry.id}
    )
    assert stored.scalar_one() == "system"


@pytest.mark.parametrize(
    ("entity_type", "entity_id", "action", "expected"),
    [
        ("Study", None, None, 3),
        ("Patient", None, None, 1),
        (None, "NCT09990001", None, 2),
        (None, None, "STUDY_INGESTED", 2),
        ("Study", "NCT09990001", "STUDY_INGESTED", 1),
        ("study", None, None, 0),  # exact match is case-sensitive
        (None, None, "study_ingested", 0),
        (None, "  NCT09990002 ", None, 1),  # surrounding whitespace is ignored
        ("   ", "", None, 4),  # blank means no filter
    ],
)
async def test_list_events_filters_exactly(
    ledger: AuditLogRepository,
    entity_type: str | None,
    entity_id: str | None,
    action: str | None,
    expected: int,
) -> None:
    entries, total = await ledger.list_events(
        entity_type=entity_type, entity_id=entity_id, action=action
    )

    assert total == expected
    assert len(entries) == expected


async def test_list_events_paginates(ledger: AuditLogRepository) -> None:
    first, total = await ledger.list_events(limit=3)
    rest, rest_total = await ledger.list_events(limit=3, offset=3)
    beyond, beyond_total = await ledger.list_events(entity_type="Study", limit=2, offset=10)

    assert (total, rest_total, beyond_total) == (4, 4, 3)
    assert len(first) == 3
    assert _keys(rest) == [("NCT09990001", "STUDY_INGESTED")]
    assert beyond == []
