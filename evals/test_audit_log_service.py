"""AuditLogService (US-1.6): live SHA-256 verification against real Postgres."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog
from app.repositories import AuditLogRepository, compute_payload_sha256, verify_entry
from app.repositories.audit_log_repository import canonical_json
from app.services import AuditLogService
from evals.audit_tampering import TAMPERINGS, tamper_with_entry, tamper_with_snapshot


async def _arrange(session: AsyncSession, *nct_ids: str) -> list[AuditLog]:
    repository = AuditLogRepository(session)
    entries = []
    for nct_id in nct_ids:
        entry = await repository.log_event(
            entity_type="Study",
            entity_id=nct_id,
            action="STUDY_INGESTED",
            actor_id="system",
            actor_role="INGESTION_SERVICE",
            payload_snapshot={"nct_id": nct_id, "overall_status": "RECRUITING"},
        )
        entries.append(entry)
    await session.commit()
    return entries


async def test_untampered_entries_verify(db_session: AsyncSession) -> None:
    await _arrange(db_session, "NCT09990001", "NCT09990002")

    page = await AuditLogService(AuditLogRepository(db_session)).list_events()

    assert page.total == 2
    assert all(item.integrity_verified for item in page.items)


async def test_tampered_snapshot_fails_verification_even_in_the_writing_session(
    db_session: AsyncSession,
) -> None:
    # Holding the written entries keeps them in the session's (weak-referencing) identity map
    # with their original snapshots, as a service that just logged them would. This only passes
    # because list_events reloads with populate_existing.
    written = await _arrange(db_session, "NCT09990001", "NCT09990002")
    tampered_id, intact_id = (entry.id for entry in written)
    await tamper_with_snapshot(db_session, tampered_id)

    page = await AuditLogService(AuditLogRepository(db_session)).list_events()

    verified = {item.id: item.integrity_verified for item in page.items}
    assert verified == {tampered_id: False, intact_id: True}
    tampered = next(item for item in page.items if item.id == tampered_id)
    assert tampered.payload_snapshot["overall_status"] == "COMPLETED"  # shows what is stored
    assert written[0].payload_snapshot["overall_status"] == "COMPLETED"  # cached copy refreshed


@pytest.mark.parametrize("column", sorted(TAMPERINGS))
async def test_altering_any_attribution_field_fails_verification(
    db_session: AsyncSession, column: str
) -> None:
    # Digest version 2 covers who, what, when and why, not only the snapshot (Part 11).
    tampered_id, intact_id = (
        e.id for e in await _arrange(db_session, "NCT09990001", "NCT09990002")
    )
    await tamper_with_entry(db_session, tampered_id, column)

    page = await AuditLogService(AuditLogRepository(db_session)).list_events()

    assert {item.id: item.integrity_verified for item in page.items} == {
        tampered_id: False,
        intact_id: True,
    }


async def _insert_legacy_entry(session: AsyncSession, snapshot: dict[str, str]) -> uuid.UUID:
    """A row as written before migration 0006: digest over the snapshot only (version 1)."""
    entry_id = uuid.uuid4()
    await session.execute(
        text(
            "INSERT INTO audit_logs (id, entity_type, entity_id, action, actor_id, actor_role, "
            "payload_snapshot, payload_sha256, digest_version) VALUES (:id, 'Study', "
            "'NCT09990001', 'STUDY_INGESTED', 'system', 'INGESTION_SERVICE', "
            "CAST(:snapshot AS jsonb), :digest, 1)"
        ),
        {
            "id": entry_id,
            "snapshot": canonical_json(snapshot),
            "digest": compute_payload_sha256(snapshot),
        },
    )
    await session.commit()
    return entry_id


async def test_legacy_entries_still_verify_by_their_snapshot(db_session: AsyncSession) -> None:
    legacy_id = await _insert_legacy_entry(db_session, {"nct_id": "NCT09990001"})
    service = AuditLogService(AuditLogRepository(db_session))

    (item,) = (await service.list_events()).items
    assert (item.id, item.digest_version, item.integrity_verified) == (legacy_id, 1, True)

    # Documented limit of version 1: attribution changes are not detected on legacy entries...
    await tamper_with_entry(db_session, legacy_id, "actor_id")
    assert (await service.list_events()).items[0].integrity_verified is True
    # ...while snapshot changes still are.
    await tamper_with_entry(db_session, legacy_id, "payload_snapshot")
    assert (await service.list_events()).items[0].integrity_verified is False


def test_unknown_digest_version_fails_closed() -> None:
    entry = AuditLog(
        payload_snapshot={"nct_id": "NCT09990001"},
        payload_sha256=compute_payload_sha256({"nct_id": "NCT09990001"}),
        digest_version=99,
    )

    assert verify_entry(entry) is False


@pytest.mark.parametrize(("limit", "offset"), [(1, 0), (1, 1), (5, 2)])
async def test_list_events_echoes_pagination(
    db_session: AsyncSession, limit: int, offset: int
) -> None:
    await _arrange(db_session, "NCT09990001", "NCT09990002")

    page = await AuditLogService(AuditLogRepository(db_session)).list_events(
        entity_type="Study", limit=limit, offset=offset
    )

    assert (page.total, page.limit, page.offset) == (2, limit, offset)
    assert len(page.items) == max(0, min(limit, 2 - offset))
