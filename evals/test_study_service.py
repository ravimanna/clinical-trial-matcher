"""StudyService orchestration (US-1.2/1.3/1.5) against real Postgres and a scripted CT.gov.

Each test runs in the conftest per-test transaction; `commit()` only releases a savepoint.
"""

import logging

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.models import AuditLog, Facility, Study, StudyCriteriaEmbedding, StudyFacility
from app.repositories import (
    AuditLogRepository,
    FacilityRepository,
    StudyCriteriaEmbeddingRepository,
    StudyRepository,
    verify_entry,
)
from app.schemas import StudyEmbeddingRefreshRequest, StudyIngestRequest, StudyIngestResponse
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
from evals.openai_fakes import (
    TEST_EMBEDDING_MODEL,
    EmbeddingTransport,
    fake_embedding_client,
    openai_error_response,
)

SHARED_HOSPITAL = ctgov_location("Synthetic General Hospital", status="RECRUITING")
SHARED_HOSPITAL_VARIANT = ctgov_location("  SYNTHETIC general hospital", "BOSTON")
UNIQUE_CENTER = ctgov_location("Synthetic Cancer Center", "Cambridge")


def _two_studies_sharing_a_hospital() -> httpx.Response:
    return ctgov_page(
        ctgov_study("NCT09990001", locations=[SHARED_HOSPITAL, UNIQUE_CENTER]),
        ctgov_study("NCT09990002", locations=[SHARED_HOSPITAL_VARIANT]),
    )


def _service(
    session: AsyncSession,
    transport: ScriptedTransport,
    embeddings: EmbeddingTransport | None = None,
) -> StudyService:
    """Without `embeddings`, OpenAI is not configured (ingestion still runs, trials unranked)."""
    return StudyService(
        fake_ctgov_client(transport, SleepSpy()),
        StudyRepository(session),
        FacilityRepository(session),
        AuditLogRepository(session),
        StudyCriteriaEmbeddingRepository(session),
        fake_embedding_client(embeddings) if embeddings is not None else None,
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


# --- Searchable representation (US-3.1) -------------------------------------------------------

CHANGED_CRITERIA = "Inclusion Criteria:\n* ECOG 0-2\n* HER2-positive"


def _page(*, changed: bool = False) -> httpx.Response:
    """Two studies; with `changed`, the second one's criteria text differs."""
    second = (
        ctgov_study("NCT09990002", eligibilityCriteria=CHANGED_CRITERIA)
        if changed
        else ctgov_study("NCT09990002")
    )
    return ctgov_page(ctgov_study("NCT09990001"), second)


async def _stored_embeddings(session: AsyncSession) -> dict[str, tuple[str, str]]:
    """NCT ID -> (source_sha256, model) for every stored vector."""
    rows = await session.execute(
        select(
            Study.nct_id,
            StudyCriteriaEmbedding.source_sha256,
            StudyCriteriaEmbedding.embedding_model,
        ).join(StudyCriteriaEmbedding, StudyCriteriaEmbedding.study_id == Study.id)
    )
    return {row.nct_id: (row.source_sha256, row.embedding_model) for row in rows}


async def test_ingest_embeds_new_trials(db_session: AsyncSession) -> None:
    embeddings = EmbeddingTransport()

    summary = await _ingest(_service(db_session, ScriptedTransport(_page()), embeddings))

    assert (summary.embedded, summary.embedding_pending) == (2, 0)
    stored = await _stored_embeddings(db_session)
    assert set(stored) == {"NCT09990001", "NCT09990002"}
    assert {model for _, model in stored.values()} == {TEST_EMBEDDING_MODEL}
    assert len(embeddings.requests) == 1  # one batched call for the page


async def test_unchanged_criteria_are_not_re_embedded(db_session: AsyncSession) -> None:
    embeddings = EmbeddingTransport()
    service = _service(db_session, ScriptedTransport(_page(), _page(changed=True)), embeddings)
    await _ingest(service)
    before = await _stored_embeddings(db_session)

    summary = await _ingest(service)

    assert (summary.embedded, summary.embedding_pending) == (1, 0)
    [_, second_call] = embeddings.inputs
    assert len(second_call) == 1 and CHANGED_CRITERIA in second_call[0]
    after = await _stored_embeddings(db_session)
    assert after["NCT09990001"] == before["NCT09990001"]
    assert after["NCT09990002"] != before["NCT09990002"]


async def test_embedding_outage_still_ingests_and_leaves_trial_unranked(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="app.services.study_service")
    embeddings = EmbeddingTransport()
    embeddings.fail_next(openai_error_response(503, "server_error", "down"))

    summary = await _ingest(_service(db_session, ScriptedTransport(_page()), embeddings))

    assert (summary.fetched, summary.embedded, summary.embedding_pending) == (2, 0, 2)
    assert await count_rows(db_session, Study) == 2
    assert await count_rows(db_session, AuditLog) == 2
    assert await _stored_embeddings(db_session) == {}
    [record] = [r for r in caplog.records if r.message == "study_embeddings.deferred"]
    assert record.__dict__["embeddings_error_code"] == "OPENAI_UNAVAILABLE"


async def test_changed_criteria_with_failed_refresh_drops_the_stale_vector(
    db_session: AsyncSession,
) -> None:
    embeddings = EmbeddingTransport()
    service = _service(db_session, ScriptedTransport(_page(), _page(changed=True)), embeddings)
    await _ingest(service)
    embeddings.fail_next(openai_error_response(503, "server_error", "down"))

    summary = await _ingest(service)

    assert (summary.embedded, summary.embedding_pending) == (0, 1)
    # The changed trial is unranked rather than ranked by text it no longer has; the
    # unchanged one keeps its vector.
    assert set(await _stored_embeddings(db_session)) == {"NCT09990001"}


async def test_refresh_embeds_pending_trials_up_to_the_limit(db_session: AsyncSession) -> None:
    await _ingest(_service(db_session, ScriptedTransport(_page())))  # no OpenAI: both pending
    embeddings = EmbeddingTransport()
    service = _service(db_session, ScriptedTransport(), embeddings)
    request = StudyEmbeddingRefreshRequest(limit=1)

    results = [await service.refresh_criteria_embeddings(request) for _ in range(3)]

    assert [(r.examined, r.refreshed, r.pending) for r in results] == [
        (2, 1, 1),
        (2, 1, 0),
        (2, 0, 0),
    ]
    assert len(embeddings.requests) == 2  # nothing left to embed on the third call
    assert set(await _stored_embeddings(db_session)) == {"NCT09990001", "NCT09990002"}


async def test_refresh_re_embeds_when_the_configured_model_changes(
    db_session: AsyncSession,
) -> None:
    await _ingest(_service(db_session, ScriptedTransport(_page()), EmbeddingTransport()))
    await db_session.execute(update(StudyCriteriaEmbedding).values(embedding_model="retired-model"))

    result = await _service(
        db_session, ScriptedTransport(), EmbeddingTransport()
    ).refresh_criteria_embeddings(StudyEmbeddingRefreshRequest())

    assert (result.refreshed, result.pending) == (2, 0)


@pytest.mark.parametrize("configured", [True, False], ids=["provider-down", "not-configured"])
async def test_refresh_failure_is_reported_and_writes_nothing(
    db_session: AsyncSession, configured: bool
) -> None:
    await _ingest(_service(db_session, ScriptedTransport(_page())))
    embeddings = EmbeddingTransport()
    embeddings.fail_next(openai_error_response(503, "server_error", "down"))
    service = _service(db_session, ScriptedTransport(), embeddings if configured else None)

    with pytest.raises(ExternalIntegrationError) as caught:
        await service.refresh_criteria_embeddings(StudyEmbeddingRefreshRequest())

    assert caught.value.error_code == "OPENAI_UNAVAILABLE"
    assert await _stored_embeddings(db_session) == {}


async def test_embedding_write_does_not_change_last_synced_at(db_session: AsyncSession) -> None:
    await _ingest(_service(db_session, ScriptedTransport(_page())))
    synced = dict((await db_session.execute(select(Study.nct_id, Study.last_synced_at))).all())

    await _service(
        db_session, ScriptedTransport(), EmbeddingTransport()
    ).refresh_criteria_embeddings(StudyEmbeddingRefreshRequest())

    db_session.expire_all()
    after = dict((await db_session.execute(select(Study.nct_id, Study.last_synced_at))).all())
    assert after == synced
