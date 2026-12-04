"""StudyService orchestration (US-1.2/1.3/1.5) against real Postgres and a scripted CT.gov.

Each test runs in the conftest per-test transaction; `commit()` only releases a savepoint.
"""

import logging

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.models import AuditLog, Facility, Study, StudyFacility
from app.repositories import (
    AuditLogRepository,
    FacilityRepository,
    StudyRepository,
    verify_entry,
)
from app.schemas import StudyIngestRequest, StudyIngestResponse
from app.schemas.actor_context import ActorContext
from app.services import StudyService
from evals.ctgov_fakes import (
    ScriptedTransport,
    SleepSpy,
    ctgov_location,
    ctgov_page,
    ctgov_study,
    fake_ctgov_client,
)
from evals.helpers import count_rows

SHARED_HOSPITAL = ctgov_location("Synthetic General Hospital", status="RECRUITING")
SHARED_HOSPITAL_VARIANT = ctgov_location("  SYNTHETIC general hospital", "BOSTON")
UNIQUE_CENTER = ctgov_location("Synthetic Cancer Center", "Cambridge")


def _two_studies_sharing_a_hospital() -> httpx.Response:
    return ctgov_page(
        ctgov_study("NCT09990001", locations=[SHARED_HOSPITAL, UNIQUE_CENTER]),
        ctgov_study("NCT09990002", locations=[SHARED_HOSPITAL_VARIANT]),
    )


def _service(session: AsyncSession, transport: ScriptedTransport) -> StudyService:
    return StudyService(
        fake_ctgov_client(transport, SleepSpy()),
        StudyRepository(session),
        FacilityRepository(session),
        AuditLogRepository(session),
    )


async def _ingest(
    service: StudyService, request: StudyIngestRequest | None = None
) -> StudyIngestResponse:
    """Ingest as the default system actor (tests that assert on actors call the service)."""
    return await service.ingest_studies(
        request or StudyIngestRequest(),
        ActorContext(actor_id="system", actor_role="INGESTION_SERVICE"),
    )


async def test_ingest_dedupes_facilities_shared_across_studies(db_session: AsyncSession) -> None:
    service = _service(db_session, ScriptedTransport(_two_studies_sharing_a_hospital()))

    summary = await _ingest(service)

    assert (summary.fetched, summary.created, summary.updated) == (2, 2, 0)
    assert summary.nct_ids == ["NCT09990001", "NCT09990002"]
    assert await count_rows(db_session, Study) == 2
    assert await count_rows(db_session, Facility) == 2  # shared hospital resolved to one record
    assert await count_rows(db_session, StudyFacility) == 3


async def test_ingest_writes_verifiable_study_ingested_audit_per_study(
    db_session: AsyncSession,
) -> None:
    service = _service(db_session, ScriptedTransport(_two_studies_sharing_a_hospital()))

    await service.ingest_studies(
        StudyIngestRequest(),
        ActorContext(actor_id="coordinator-7", actor_role="CLINICAL_COORDINATOR"),
    )

    entries = list(await db_session.scalars(select(AuditLog).order_by(AuditLog.entity_id)))
    assert [e.entity_id for e in entries] == ["NCT09990001", "NCT09990002"]
    for entry in entries:
        assert (entry.entity_type, entry.action) == ("Study", "STUDY_INGESTED")
        assert (entry.actor_id, entry.actor_role) == ("coordinator-7", "CLINICAL_COORDINATOR")
        assert entry.reason_for_change == "ClinicalTrials.gov v2 protocol ingestion"
        assert entry.payload_snapshot["nct_id"] == entry.entity_id
        assert verify_entry(entry)


async def test_reingestion_counts_created_versus_updated(db_session: AsyncSession) -> None:
    transport = ScriptedTransport(
        _two_studies_sharing_a_hospital(),
        ctgov_page(
            ctgov_study("NCT09990001", locations=[SHARED_HOSPITAL]),
            ctgov_study("NCT09990002", locations=[SHARED_HOSPITAL_VARIANT]),
            ctgov_study("NCT09990003", locations=[UNIQUE_CENTER]),
        ),
    )
    service = _service(db_session, transport)
    await _ingest(service)
    await db_session.commit()

    summary = await _ingest(service)

    assert (summary.fetched, summary.created, summary.updated) == (3, 1, 2)
    assert await count_rows(db_session, Study) == 3
    assert await count_rows(db_session, Facility) == 2
    # NCT09990001 dropped Synthetic Cancer Center; NCT09990003 now links it instead.
    assert await count_rows(db_session, StudyFacility) == 3
    assert await count_rows(db_session, AuditLog) == 5  # the ledger only ever appends


async def test_ingest_forwards_filters_to_ctgov(db_session: AsyncSession) -> None:
    transport = ScriptedTransport(ctgov_page())
    service = _service(db_session, transport)

    summary = await _ingest(
        service,
        StudyIngestRequest(
            condition="breast cancer", overall_status=["NOT_YET_RECRUITING"], page_size=5
        ),
    )

    assert (summary.fetched, summary.nct_ids) == (0, [])
    params = transport.requests[0].url.params
    assert (params["query.cond"], params["filter.overallStatus"], params["pageSize"]) == (
        "breast cancer",
        "NOT_YET_RECRUITING",
        "5",
    )


async def test_upstream_outage_writes_nothing(db_session: AsyncSession) -> None:
    service = _service(db_session, ScriptedTransport(httpx.Response(503), repeat_last=True))

    with pytest.raises(ExternalIntegrationError):
        await _ingest(service)

    assert await count_rows(db_session, Study) == 0
    assert await count_rows(db_session, AuditLog) == 0


async def test_get_study_returns_detail_with_facilities(db_session: AsyncSession) -> None:
    service = _service(db_session, ScriptedTransport(_two_studies_sharing_a_hospital()))
    await _ingest(service)
    await db_session.commit()

    detail = await service.get_study("NCT09990001")

    assert detail.nct_id == "NCT09990001"
    assert (detail.min_age_years, detail.max_age_years, detail.sex) == (18, 75, "FEMALE")
    assert sorted(link.facility.facility_name for link in detail.study_facilities) == [
        "Synthetic Cancer Center",
        "Synthetic General Hospital",
    ]


async def test_get_study_raises_not_found_for_unknown_nct_id(db_session: AsyncSession) -> None:
    service = _service(db_session, ScriptedTransport())

    with pytest.raises(ResourceNotFoundError, match="NCT00000000"):
        await service.get_study("NCT00000000")


async def test_list_studies_returns_paginated_summaries(db_session: AsyncSession) -> None:
    service = _service(db_session, ScriptedTransport(_two_studies_sharing_a_hospital()))
    await _ingest(service)
    await db_session.commit()

    page = await service.list_studies(limit=1, offset=1)

    assert (page.total, page.limit, page.offset) == (2, 1, 1)
    assert [item.nct_id for item in page.items] == ["NCT09990001"]


async def test_ingest_emits_structured_summary_log(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    # INFO must be enabled for the record to be built: that is when a reserved LogRecord key
    # (e.g. bare "created") in `extra` would raise instead of logging.
    caplog.set_level(logging.INFO, logger="app.services.study_service")
    service = _service(db_session, ScriptedTransport(_two_studies_sharing_a_hospital()))

    await _ingest(service)

    [record] = [r for r in caplog.records if r.getMessage() == "studies.ingested"]
    fields = vars(record)
    assert (fields["studies_fetched"], fields["studies_created"], fields["studies_updated"]) == (
        2,
        2,
        0,
    )
    assert fields["studies_latency_ms"] >= 0
