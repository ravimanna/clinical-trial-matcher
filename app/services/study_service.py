"""Study ingestion, catalog and searchable-representation use cases (US-1.2–1.5, US-3.1)."""

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass

from app.clients.clinical_trials import ClinicalTrialsClient
from app.clients.embedding_client import EmbeddingClient
from app.clients.openai_errors import not_configured as openai_not_configured
from app.core.audit_events import AUDIT_ACTION_STUDY_INGESTED, AUDIT_ENTITY_STUDY
from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.domain.candidate_trials import (
    embedding_source_sha256,
    needs_embedding,
    trial_embedding_text,
)
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.facility_repository import FacilityRepository
from app.repositories.study_criteria_embedding_repository import StudyCriteriaEmbeddingRepository
from app.repositories.study_repository import StudyRepository
from app.schemas.actor_context import ActorContext
from app.schemas.study import (
    PaginatedStudiesResponse,
    StudyDetailRead,
    StudyEmbeddingRefreshRequest,
    StudyEmbeddingRefreshResult,
    StudyEmbeddingSource,
    StudyIngestRequest,
    StudyIngestResponse,
    StudySummaryRead,
)

logger = logging.getLogger(__name__)

INGESTION_REASON = "ClinicalTrials.gov v2 protocol ingestion"


@dataclass(frozen=True)
class _PendingEmbedding:
    source: StudyEmbeddingSource
    text: str
    source_sha256: str


class StudyService:
    def __init__(
        self,
        clinical_trials_client: ClinicalTrialsClient,
        study_repository: StudyRepository,
        facility_repository: FacilityRepository,
        audit_log_repository: AuditLogRepository,
        embedding_repository: StudyCriteriaEmbeddingRepository,
        embedding_client: EmbeddingClient | None,
    ) -> None:
        self._ctgov = clinical_trials_client
        self._studies = study_repository
        self._facilities = facility_repository
        self._audit = audit_log_repository
        self._embeddings = embedding_repository
        # None when OPENAI_API_KEY is unset: ingestion still works, trials stay unranked.
        self._embedder = embedding_client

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
        sources: list[StudyEmbeddingSource] = []
        for normalized in studies:
            study, created = await self._studies.upsert_study(normalized, facilities_by_key)
            created_count += created
            sources.append(StudyEmbeddingSource.model_validate(study))
            await self._audit.log_event(
                entity_type=AUDIT_ENTITY_STUDY,
                entity_id=normalized.nct_id,
                action=AUDIT_ACTION_STUDY_INGESTED,
                actor_id=actor.actor_id,
                actor_role=actor.actor_role,
                reason_for_change=INGESTION_REASON,
                payload_snapshot=normalized.model_dump(mode="json"),
            )

        embedded, embedding_pending = await self._refresh_after_ingest(sources)
        summary = StudyIngestResponse(
            fetched=len(studies),
            created=created_count,
            updated=len(studies) - created_count,
            nct_ids=[study.nct_id for study in studies],
            embedded=embedded,
            embedding_pending=embedding_pending,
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

    async def refresh_criteria_embeddings(
        self, request: StudyEmbeddingRefreshRequest
    ) -> StudyEmbeddingRefreshResult:
        """Embed up to `limit` trials whose representation is missing or out of date.

        The operator asked for this work, so a provider failure is reported (502) and nothing
        is written, unlike ingestion, which carries on without it.
        """
        sources = await self._studies.list_embedding_sources()
        pending = await self._pending_embeddings(sources)
        batch = pending[: request.limit]
        if batch:
            await self._embed_and_store(batch, self._require_embedder())
        return StudyEmbeddingRefreshResult(
            examined=len(sources), refreshed=len(batch), pending=len(pending) - len(batch)
        )

    async def _refresh_after_ingest(
        self, sources: Sequence[StudyEmbeddingSource]
    ) -> tuple[int, int]:
        """(embedded, still pending). Runs after the upsert, in the same transaction.

        A provider failure never fails ingestion: the trials' out-of-date vectors are removed,
        so they are listed unranked instead of ranked by text they no longer have.
        """
        pending = await self._pending_embeddings(sources)
        if not pending:
            return 0, 0
        try:
            await self._embed_and_store(pending, self._require_embedder())
        except ExternalIntegrationError as exc:
            await self._embeddings.delete_for_studies([item.source.id for item in pending])
            logger.warning(
                "study_embeddings.deferred",
                extra={
                    "embeddings_pending_count": len(pending),
                    "embeddings_error_code": exc.error_code,
                },
            )
            return 0, len(pending)
        return len(pending), 0

    async def _pending_embeddings(
        self, sources: Sequence[StudyEmbeddingSource]
    ) -> list[_PendingEmbedding]:
        stored = await self._embeddings.find_by_study_ids([source.id for source in sources])
        model = self._embedder.model if self._embedder is not None else None
        pending: list[_PendingEmbedding] = []
        for source in sources:
            text = trial_embedding_text(source)
            sha = embedding_source_sha256(text)
            if needs_embedding(sha, model, stored.get(source.id)):
                pending.append(_PendingEmbedding(source=source, text=text, source_sha256=sha))
        return pending

    async def _embed_and_store(
        self, pending: Sequence[_PendingEmbedding], embedder: EmbeddingClient
    ) -> None:
        # Every vector is computed before the first write, so a failure leaves nothing partial.
        vectors = await embedder.embed_texts([item.text for item in pending])
        for item, vector in zip(pending, vectors, strict=True):
            await self._embeddings.upsert_embedding(
                item.source.id,
                embedding=vector,
                source_sha256=item.source_sha256,
                embedding_model=embedder.model,
            )
        logger.info(
            "study_embeddings.refreshed",
            extra={"embeddings_refreshed_count": len(pending), "embedding_model": embedder.model},
        )

    def _require_embedder(self) -> EmbeddingClient:
        if self._embedder is None:
            raise openai_not_configured()
        return self._embedder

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
