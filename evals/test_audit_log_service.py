"""AuditLogService (US-1.6): live SHA-256 verification against real Postgres."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog
from app.repositories import AuditLogRepository
from app.services import AuditLogService
from evals.audit_tampering import tamper_with_snapshot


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
