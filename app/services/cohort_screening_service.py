"""Screen the synthetic patient registry for one trial (US-3.3).

One request, one transaction, in three phases so the session is never shared across tasks:

1. Read, sequentially: the trial, every patient's chart and location, the trial's stored matches.
   The screening rules (`app/domain/cohort_screening.py`) then exclude on hard rules only, reuse
   results that judged exactly today's chart and trial, and order the rest.
2. Decide, concurrently and outside the session: up to `max_candidates` pairs go through
   `MatchEvaluationService.decide()`, the same path as a single evaluation (US-2.4), with at most
   `max_concurrent_model_calls` in flight. An upstream failure fails that candidate only.
3. Write, sequentially: each decision through `MatchEvaluationService.record()`, then one
   `COHORT_SCREENING` audit entry for the run, all committed with the request.

A patient's location is used only to measure site distance: it is never sent to the AI provider,
logged, or returned.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime

from app.clients.embedding_client import EmbeddingClient
from app.clients.llm_clinical_reasoner import LLMClinicalReasoner
from app.core.audit_events import AUDIT_ACTION_COHORT_SCREENING, AUDIT_ENTITY_COHORT_SCREENING
from app.core.clock import utc_now
from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.domain.candidate_trials import patient_query_text
from app.domain.cohort_screening import (
    cosine_distance,
    nearest_site,
    order_for_evaluation,
    plan_screening,
    shortlist_order,
)
from app.domain.site_distance import (
    resolve_patient_location,
    select_nearby_sites,
    zip_codes_to_look_up,
)
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.study_criteria_embedding_repository import StudyCriteriaEmbeddingRepository
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.repositories.trial_match_repository import TrialMatchRepository
from app.repositories.zip_centroid_repository import ZipCentroidRepository
from app.schemas.actor_context import ActorContext
from app.schemas.cohort_screening import (
    CandidateSource,
    CohortScreeningAuditSnapshot,
    CohortScreeningRead,
    CohortScreeningRequest,
    ExistingMatchRecord,
    FailedCandidate,
    NearestSiteStatus,
    PatientLocation,
    ShortlistEntry,
)
from app.schemas.eligibility import (
    EligibilityEvaluation,
    EligibilityStatus,
    PatientClinicalContext,
    StudyEvaluationRecord,
    TrialMatchSummaryRead,
)
from app.schemas.study_site import StudySiteRead
from app.services.match_evaluation_service import MatchEvaluationService

logger = logging.getLogger(__name__)

# Decision D-13: one bound on concurrent model calls for every batch evaluation.
MAX_CONCURRENT_MODEL_CALLS = 5
COHORT_SCREENING_REASON = "Cohort screening: hard rules for every registry patient, then evaluation"


class CohortScreeningService:
    def __init__(
        self,
        study_repository: StudyRepository,
        synthetic_patient_repository: SyntheticPatientRepository,
        trial_match_repository: TrialMatchRepository,
        study_criteria_embedding_repository: StudyCriteriaEmbeddingRepository,
        zip_centroid_repository: ZipCentroidRepository,
        audit_log_repository: AuditLogRepository,
        reasoner: LLMClinicalReasoner | None,
        embedding_client: EmbeddingClient | None,
        *,
        max_concurrent_model_calls: int = MAX_CONCURRENT_MODEL_CALLS,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._studies = study_repository
        self._patients = synthetic_patient_repository
        self._matches = trial_match_repository
        self._embeddings = study_criteria_embedding_repository
        self._zip_centroids = zip_centroid_repository
        self._audit = audit_log_repository
        # The one decide-then-record path, shared with single-pair evaluation (US-2.4).
        self._evaluations = MatchEvaluationService(
            trial_match_repository, audit_log_repository, reasoner
        )
        # Reuse requires an AI verdict from this model; None when OPENAI_API_KEY is unset.
        self._current_model = reasoner.model if reasoner is not None else None
        # None when OPENAI_API_KEY is unset: candidates are then taken in patient ID order.
        self._embedder = embedding_client
        self._max_concurrent_model_calls = max_concurrent_model_calls
        self._clock = clock

    async def screen_cohort(
        self, request: CohortScreeningRequest, actor: ActorContext
    ) -> CohortScreeningRead:
        started = time.perf_counter()
        study = await self._studies.get_for_evaluation(request.nct_id)
        if study is None:
            raise ResourceNotFoundError(f"Study {request.nct_id} not found.")
        study_record = StudyEvaluationRecord.model_validate(study)
        await self._matches.lock_study_for_screening(study.id)

        patients = {p.chart.patient_id: p for p in await self._patients.list_for_screening()}
        existing = {
            match.summary.patient_id: match for match in await self._existing_matches(study.id)
        }
        plan = plan_screening(
            study_record,
            list(patients.values()),
            existing,
            current_model=self._current_model,
        )

        distances = None
        if len(plan.pending_patient_ids) > request.max_candidates:
            distances = await self._similarity(
                study.id, [patients[pid].chart for pid in plan.pending_patient_ids]
            )
        ordered = order_for_evaluation(plan.pending_patient_ids, distances)
        selected, beyond_cap = ordered[: request.max_candidates], ordered[request.max_candidates :]

        decisions = await self._decide_all(study_record, [patients[pid].chart for pid in selected])
        evaluated: list[TrialMatchSummaryRead] = []
        failed: list[FailedCandidate] = []
        for patient_id, decision in zip(selected, decisions, strict=True):
            if isinstance(decision, ExternalIntegrationError):
                failed.append(
                    FailedCandidate(patient_id=patient_id, error_code=decision.error_code)
                )
                continue
            result, _ = await self._evaluations.record(
                decision,
                study_record,
                study_id=study.id,
                synthetic_patient_id=patients[patient_id].synthetic_patient_id,
                force_llm=False,
                actor=actor,
            )
            evaluated.append(result)

        decided = [(match.summary, CandidateSource.REUSED) for match in plan.reused] + [
            (match, CandidateSource.EVALUATED) for match in evaluated
        ]
        candidates = [
            (match, source)
            for match, source in decided
            if match.overall_status is not EligibilityStatus.INELIGIBLE
        ]
        sites = await self._nearest_sites(
            request.nct_id,
            [patients[match.patient_id].location for match, _ in candidates],
            radius_miles=request.radius_miles,
        )
        shortlist = shortlist_order(
            [
                _shortlist_entry(match, source, site, site_status)
                for (match, source), (site, site_status) in zip(candidates, sites, strict=True)
            ]
        )

        result = CohortScreeningRead(
            screening_id=uuid.uuid4(),
            nct_id=study_record.nct_id,
            study_brief_title=study_record.brief_title,
            screened_at=self._clock(),
            max_candidates=request.max_candidates,
            radius_miles=request.radius_miles,
            registry_total=len(patients),
            excluded_count=len(plan.excluded_patient_ids),
            excluded_by_reason=plan.excluded_by_reason,
            candidate_total=len(patients) - len(plan.excluded_patient_ids),
            reused_count=len(plan.reused),
            evaluated_count=len(evaluated),
            failed=failed,
            not_evaluated_count=len(beyond_cap),
            ranking_applied=distances is not None,
            ineligible_count=len(decided) - len(candidates),
            shortlist=shortlist,
        )
        await self._audit.log_event(
            entity_type=AUDIT_ENTITY_COHORT_SCREENING,
            entity_id=str(result.screening_id),
            action=AUDIT_ACTION_COHORT_SCREENING,
            actor_id=actor.actor_id,
            actor_role=actor.actor_role,
            reason_for_change=COHORT_SCREENING_REASON,
            payload_snapshot=CohortScreeningAuditSnapshot(
                screening=result.model_dump(mode="json", exclude={"shortlist"}),
                excluded_patient_ids=plan.excluded_patient_ids,
                reused_patient_ids=[match.summary.patient_id for match in plan.reused],
                evaluated_patient_ids=[match.patient_id for match in evaluated],
                not_evaluated_patient_ids=beyond_cap,
                shortlisted_patient_ids=[entry.patient_id for entry in shortlist],
            ).model_dump(mode="json"),
        )
        logger.info(
            "cohort_screening.completed",
            extra={
                "nct_id": result.nct_id,
                "cohort_screening_id": str(result.screening_id),
                "cohort_screening_registry_total": result.registry_total,
                "cohort_screening_excluded": result.excluded_count,
                "cohort_screening_reused": result.reused_count,
                "cohort_screening_evaluated": result.evaluated_count,
                "cohort_screening_failed": len(result.failed),
                "cohort_screening_not_evaluated": result.not_evaluated_count,
                "cohort_screening_shortlisted": len(result.shortlist),
                "cohort_screening_ranking_applied": result.ranking_applied,
                "cohort_screening_latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return result

    async def _existing_matches(self, study_id: uuid.UUID) -> list[ExistingMatchRecord]:
        return [
            ExistingMatchRecord(
                summary=TrialMatchSummaryRead.model_validate(match),
                evaluated_patient_sha256=match.evaluated_patient_sha256,
                evaluated_study_sha256=match.evaluated_study_sha256,
                reasoning_version=match.reasoning_version,
            )
            for match in await self._matches.list_for_study(study_id)
        ]

    async def _similarity(
        self, study_id: uuid.UUID, charts: Sequence[PatientClinicalContext]
    ) -> dict[str, float] | None:
        """Each chart's distance to the trial's stored vector, or None to fall back to ID order.

        Only clinical facts are embedded (`patient_query_text()`, US-3.1): no location, no ID.
        """
        if self._embedder is None:
            return None
        stored = await self._embeddings.get_embedding(study_id)
        if stored is None or stored[1] != self._embedder.model:
            return None
        trial_vector = stored[0]
        try:
            vectors = await self._embedder.embed_texts([patient_query_text(c) for c in charts])
        except ExternalIntegrationError as exc:
            logger.warning(
                "cohort_screening.ranking_skipped",
                extra={"cohort_screening_error_code": exc.error_code},
            )
            return None
        if any(len(vector) != len(trial_vector) for vector in vectors):
            return None
        return {
            chart.patient_id: cosine_distance(vector, trial_vector)
            for chart, vector in zip(charts, vectors, strict=True)
        }

    async def _decide_all(
        self, study: StudyEvaluationRecord, charts: Sequence[PatientClinicalContext]
    ) -> list[EligibilityEvaluation | ExternalIntegrationError]:
        """Every decision, at most `max_concurrent_model_calls` at once; none touches the session.

        An upstream failure is returned in that candidate's place, so the rest of the run goes on.
        """
        semaphore = asyncio.Semaphore(self._max_concurrent_model_calls)

        async def decide(
            chart: PatientClinicalContext,
        ) -> EligibilityEvaluation | ExternalIntegrationError:
            async with semaphore:
                try:
                    return await self._evaluations.decide(study, chart, force_llm=False)
                except ExternalIntegrationError as exc:
                    logger.warning(
                        "cohort_screening.candidate_failed",
                        extra={
                            "nct_id": study.nct_id,
                            "patient_id": chart.patient_id,
                            "cohort_screening_error_code": exc.error_code,
                        },
                    )
                    return exc

        return list(await asyncio.gather(*(decide(chart) for chart in charts)))

    async def _nearest_sites(
        self, nct_id: str, locations: Sequence[PatientLocation], *, radius_miles: float
    ) -> list[tuple[StudySiteRead | None, NearestSiteStatus]]:
        """Each patient's nearest recruiting site (US-3.2), from one read of sites and zip codes."""
        if not locations:
            return []
        sites = await self._studies.list_sites(nct_id) or []
        zip_codes: set[str] = set()
        for location in locations:
            zip_codes |= zip_codes_to_look_up(sites, location.zip_code)
        zip_centres = await self._zip_centroids.find_by_zip_codes(zip_codes)
        nearest: list[tuple[StudySiteRead | None, NearestSiteStatus]] = []
        for location in locations:
            point, _ = resolve_patient_location(
                location.latitude, location.longitude, location.zip_code, zip_centres
            )
            nearby = select_nearby_sites(
                sites,
                point,
                radius_miles=radius_miles,
                recruiting_only=True,
                zip_centres=zip_centres,
            )
            nearest.append(nearest_site(nearby))
        return nearest


def _shortlist_entry(
    match: TrialMatchSummaryRead,
    source: CandidateSource,
    site: StudySiteRead | None,
    site_status: NearestSiteStatus,
) -> ShortlistEntry:
    return ShortlistEntry(
        match_id=match.id,
        patient_id=match.patient_id,
        overall_status=match.overall_status,
        missing_information_flags=list(match.missing_information_flags),
        evaluated_at=match.evaluated_at,
        is_stale=match.is_stale,
        review_status=match.review_status,
        source=source,
        nearest_site=site,
        nearest_site_status=site_status,
    )
