"""Study ingestion and catalog use cases (US-1.2, US-1.3, US-1.4, US-1.5)."""

import logging
import time

from app.clients.clinical_trials import ClinicalTrialsClient
from app.core.audit_events import AUDIT_ACTION_STUDY_INGESTED, AUDIT_ENTITY_STUDY
from app.core.exceptions import ResourceNotFoundError
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.facility_repository import FacilityRepository
from app.repositories.study_repository import StudyRepository
from app.schemas.actor_context import ActorContext
from app.schemas.study import (
    PaginatedStudiesResponse,
    StudyDetailRead,
    StudyIngestRequest,
    StudyIngestResponse,
    StudySummaryRead,
)

logger = logging.getLogger(__name__)

INGESTION_REASON = "ClinicalTrials.gov v2 protocol ingestion"


class StudyService:
    def __init__(
        self,
        clinical_trials_client: ClinicalTrialsClient,
        study_repository: StudyRepository,
        facility_repository: FacilityRepository,
        audit_log_repository: AuditLogRepository,
    ) -> None:
        self._ctgov = clinical_trials_client
        self._studies = study_repository
        self._facilities = facility_repository
        self._audit = audit_log_repository

    async def ingest_studies(
        self, request: StudyIngestRequest, actor: ActorContext
    ) -> StudyIngestResponse:
        """Fetch, upsert, and audit one page of studies inside the caller's single transaction.

        The upstream fetch happens before any write, so an outage leaves the database untouched;
        each audit row shares the transaction of the upsert it records (21 CFR Part 11).
        """
        started = time.perf_counter()
        studies = await self._ctgov.fetch_studies(
            condition=request.condition,
            intervention=request.intervention,
            overall_status=request.overall_status,
            page_size=request.page_size,
        )
        # One batched upsert across the whole page: a hospital shared by several studies
        # resolves to a single canonical Facility before any study links to it.
        facilities_by_key = await self._facilities.upsert_many(
            [location for study in studies for location in study.locations]
        )

        created_count = 0
        for normalized in studies:
            _, created = await self._studies.upsert_study(normalized, facilities_by_key)
            created_count += created
            await self._audit.log_event(
                entity_type=AUDIT_ENTITY_STUDY,
                entity_id=normalized.nct_id,
                action=AUDIT_ACTION_STUDY_INGESTED,
                actor_id=actor.actor_id,
                actor_role=actor.actor_role,
                reason_for_change=INGESTION_REASON,
                payload_snapshot=normalized.model_dump(mode="json"),
            )

        summary = StudyIngestResponse(
            fetched=len(studies),
            created=created_count,
            updated=len(studies) - created_count,
            nct_ids=[study.nct_id for study in studies],
        )
        logger.info(
            "studies.ingested",
            # Prefixed keys: bare "created" would collide with a reserved LogRecord attribute.
            extra={
                "studies_fetched": summary.fetched,
                "studies_created": summary.created,
                "studies_updated": summary.updated,
                "studies_latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return summary

    async def list_studies(self, *, limit: int = 20, offset: int = 0) -> PaginatedStudiesResponse:
        items, total = await self._studies.list_studies(limit=limit, offset=offset)
        return PaginatedStudiesResponse(
            items=[StudySummaryRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_study(self, nct_id: str) -> StudyDetailRead:
        study = await self._studies.get_by_nct_id(nct_id)
        if study is None:
            raise ResourceNotFoundError(f"Study {nct_id} not found.")
        return StudyDetailRead.model_validate(study)
