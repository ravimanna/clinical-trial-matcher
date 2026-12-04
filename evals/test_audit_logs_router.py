"""`GET /api/v1/audit-logs` end-to-end via ASGITransport (US-1.6) against real Postgres."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import AuditLogRepository
from evals.audit_tampering import tamper_with_snapshot
from evals.helpers import ApiClientFactory, assert_problem, stepping_clock

T0 = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
ARRANGED = [
    ("Study", "NCT09990001", "STUDY_INGESTED"),
    ("Study", "NCT09990002", "STUDY_INGESTED"),
    ("Patient", "SYNTH-PT-0001", "COHORT_SCREENING"),
]


@pytest.fixture
async def arranged_ids(db_session: AsyncSession) -> list[uuid.UUID]:
    repository = AuditLogRepository(db_session, clock=stepping_clock(T0))
    ids = []
    for minutes, (entity_type, entity_id, action) in enumerate(ARRANGED):
        entry = await repository.log_event(
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            actor_id="coordinator-7",
            actor_role="CLINICAL_COORDINATOR",
            reason_for_change="Synthetic arrange",
            payload_snapshot={"entity": entity_id, "nested": {"n": minutes}},
        )
        ids.append(entry.id)
    # Commit before the request so the request's unit of work cannot undo the arrangement.
    await db_session.commit()
    return ids


@pytest.fixture
async def api(
    arranged_ids: list[uuid.UUID], api_client: ApiClientFactory
) -> AsyncIterator[httpx.AsyncClient]:
    async with api_client() as client:
        yield client


async def test_lists_newest_first_with_full_shape(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/v1/audit-logs")

    body = response.json()
    assert response.status_code == 200
    assert (body["total"], body["limit"], body["offset"]) == (3, 20, 0)
    assert [item["entity_id"] for item in body["items"]] == [
        "SYNTH-PT-0001",
        "NCT09990002",
        "NCT09990001",
    ]
    newest = body["items"][0]
    assert set(newest) == {
        "id",
        "entity_type",
        "entity_id",
        "action",
        "actor_id",
        "actor_role",
        "reason_for_change",
        "payload_snapshot",
        "payload_sha256",
        "digest_version",
        "recorded_at_utc",
        "integrity_verified",
    }
    assert newest["payload_snapshot"] == {"entity": "SYNTH-PT-0001", "nested": {"n": 2}}
    assert datetime.fromisoformat(newest["recorded_at_utc"]) == T0 + timedelta(minutes=2)
    assert len(newest["payload_sha256"]) == 64
    assert all(item["integrity_verified"] is True for item in body["items"])


@pytest.mark.parametrize(
    ("params", "expected_ids"),
    [
        ({"entity_type": "Study"}, ["NCT09990002", "NCT09990001"]),
        ({"entity_id": "SYNTH-PT-0001"}, ["SYNTH-PT-0001"]),
        ({"action": "STUDY_INGESTED", "entity_id": "NCT09990001"}, ["NCT09990001"]),
        ({"entity_type": "study"}, []),
    ],
)
async def test_filters(
    api: httpx.AsyncClient, params: dict[str, str], expected_ids: list[str]
) -> None:
    body = (await api.get("/api/v1/audit-logs", params=params)).json()

    assert [item["entity_id"] for item in body["items"]] == expected_ids
    assert body["total"] == len(expected_ids)


async def test_paginates(api: httpx.AsyncClient) -> None:
    body = (await api.get("/api/v1/audit-logs", params={"limit": 2, "offset": 2})).json()

    assert (body["total"], body["limit"], body["offset"]) == (3, 2, 2)
    assert [item["entity_id"] for item in body["items"]] == ["NCT09990001"]


async def test_tampered_row_reports_integrity_failure(
    api: httpx.AsyncClient, db_session: AsyncSession, arranged_ids: list[uuid.UUID]
) -> None:
    await tamper_with_snapshot(db_session, arranged_ids[1])

    body = (await api.get("/api/v1/audit-logs")).json()

    verified = {item["entity_id"]: item["integrity_verified"] for item in body["items"]}
    assert verified == {"SYNTH-PT-0001": True, "NCT09990002": False, "NCT09990001": True}


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"entity_id": "x" * 101}],
)
async def test_rejects_invalid_query_with_problem_details(
    api: httpx.AsyncClient, params: dict[str, int | str]
) -> None:
    response = await api.get("/api/v1/audit-logs", params=params)

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
