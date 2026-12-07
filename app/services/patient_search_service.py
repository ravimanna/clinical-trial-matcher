"""Find one patient's best-matching trials (US-3.4).

One request, one transaction, in three phases so the session is never shared across tasks:

1. Read, sequentially: the patient's chart and location, the candidate trials from US-3.1's
   retrieval (hard rules first, then relevance), their trial facts and the patient's stored
   matches. The search rules (`app/domain/patient_search.py`) reuse results that judged exactly
   today's chart and trial and keep the rest in relevance order.
2. Decide, concurrently and outside the session: up to `max_trials` pairs go through
   `MatchEvaluationService.decide_many()`, the same path as a single evaluation (US-2.4).
3. Write, sequentially: each decision through `MatchEvaluationService.record()`, then one
   `PATIENT_SEARCH` audit entry, all committed with the request.

The patient's location is used only to measure site distance: it is never sent to the AI
provider, logged, or returned.
"""

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime

from app.clients.embedding_client import EmbeddingClient
from app.clients.llm_clinical_reasoner import LLMClinicalReasoner
from app.core.audit_events import AUDIT_ACTION_PATIENT_SEARCH, AUDIT_ENTITY_PATIENT_SEARCH
from app.core.clock import utc_now
from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.domain.patient_search import plan_search, result_order
from app.domain.site_distance import (
    nearest_measured_sites,
    resolve_patient_location,
    select_nearby_sites,
    zip_codes_to_look_up,
)
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.repositories.trial_match_repository import TrialMatchRepository
from app.repositories.zip_centroid_repository import ZipCentroidRepository
from app.schemas.actor_context import ActorContext
from app.schemas.candidate_trial import CandidateTrialRead
from app.schemas.cohort_screening import CandidateSource, ExistingMatchRecord, PatientLocation
from app.schemas.eligibility import EligibilityStatus, StudyEvaluationRecord, TrialMatchSummaryRead
from app.schemas.patient_search import (
    PATIENT_SEARCH_NEAREST_SITES,
    FailedTrial,
    PatientSearchAuditSnapshot,
    PatientSearchRead,
    PatientSearchRequest,
    PatientSearchResult,
)
from app.schemas.study_site import DistanceStatus, NearbySites
from app.services.candidate_trial_service import CandidateTrialService
from app.services.match_evaluation_service import (
    MAX_CONCURRENT_MODEL_CALLS,
    MatchEvaluationService,
)

logger = logging.getLogger(__name__)

PATIENT_SEARCH_REASON = "Patient search: hard rules for every recruiting trial, then evaluation"


class PatientSearchService:
    def __init__(
        self,
        synthetic_patient_repository: SyntheticPatientRepository,
        study_repository: StudyRepository,
        trial_match_repository: TrialMatchRepository,
        zip_centroid_repository: ZipCentroidRepository,
        audit_log_repository: AuditLogRepository,
        reasoner: LLMClinicalReasoner | None,
        embedding_client: EmbeddingClient | None,
        *,
        max_concurrent_model_calls: int = MAX_CONCURRENT_MODEL_CALLS,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._patients = synthetic_patient_repository
        self._studies = study_repository
        self._matches = trial_match_repository
        self._zip_centroids = zip_centroid_repository
        self._audit = audit_log_repository
        # The one retrieval path (US-3.1) and the one decide-then-record path (US-2.4).
        self._retrieval = CandidateTrialService(
            synthetic_patient_repository, study_repository, embedding_client
        )
        self._evaluations = MatchEvaluationService(
            trial_match_repository, audit_log_repository, reasoner
        )
        # Reuse requires an AI verdict from this model; None when OPENAI_API_KEY is unset.
        self._current_model = reasoner.model if reasoner is not None else None
        self._max_concurrent_model_calls = max_concurrent_model_calls
        self._clock = clock

    async def search_trials(
        self, request: PatientSearchRequest, actor: ActorContext
    ) -> PatientSearchRead:
        started = time.perf_counter()
        patient = await self._patients.get_screening_record(request.patient_id)
        if patient is None:
            raise ResourceNotFoundError(f"Synthetic patient {request.patient_id} not found.")
        await self._matches.lock_patient_for_search(patient.synthetic_patient_id)

        selection = await self._retrieval.select_candidate_trials(patient.chart)
        candidates = {candidate.nct_id: candidate for candidate in selection.candidates}
        relevance = {nct_id: rank for rank, nct_id in enumerate(candidates, start=1)}
        studies = {
            study.nct_id: study for study in await self._studies.list_for_evaluation(candidates)
        }
        records = {nct_id: StudyEvaluationRecord.model_validate(s) for nct_id, s in studies.items()}
        existing = {
            match.summary.nct_id: match
            for match in map(
                ExistingMatchRecord.model_validate,
                await self._matches.list_for_patient(patient.synthetic_patient_id),
            )
        }
        plan = plan_search(
            selection.candidates,
            records,
            existing,
            patient.chart,
            current_model=self._current_model,
        )
        selected = plan.pending_nct_ids[: request.max_trials]
        beyond_cap = plan.pending_nct_ids[request.max_trials :]

        decisions = await self._evaluations.decide_many(
            [(records[nct_id], patient.chart) for nct_id in selected],
            max_concurrent=self._max_concurrent_model_calls,
        )
        evaluated: list[TrialMatchSummaryRead] = []
        failed: list[FailedTrial] = []
        for nct_id, decision in zip(selected, decisions, strict=True):
            if isinstance(decision, ExternalIntegrationError):
                failed.append(FailedTrial(nct_id=nct_id, error_code=decision.error_code))
                continue
            result, _ = await self._evaluations.record(
                decision,
                records[nct_id],
                study_id=studies[nct_id].id,
                synthetic_patient_id=patient.synthetic_patient_id,
                force_llm=False,
                actor=actor,
            )
            evaluated.append(result)

        decided = [(match.summary, CandidateSource.REUSED) for match in plan.reused] + [
            (match, CandidateSource.EVALUATED) for match in evaluated
        ]
        listed = [
            (match, source)
            for match, source in decided
            if match.overall_status is not EligibilityStatus.INELIGIBLE
        ]
        nearby = await self._nearby_sites(
            patient.location,
            [studies[match.nct_id].id for match, _ in listed],
            radius_miles=request.radius_miles,
        )
        results = result_order(
            [
                _result(match, source, candidates[match.nct_id], relevance[match.nct_id], sites)
                for (match, source), sites in zip(listed, nearby, strict=True)
            ]
        )

        search = PatientSearchRead(
            search_id=uuid.uuid4(),
            patient_id=patient.chart.patient_id,
            searched_at=self._clock(),
            max_trials=request.max_trials,
            radius_miles=request.radius_miles,
            candidate_total=len(candidates),
            ranking_applied=selection.ranking_applied,
            reused_count=len(plan.reused),
            evaluated_count=len(evaluated),
            failed=failed,
            not_evaluated_count=len(beyond_cap),
            ineligible_count=len(decided) - len(listed),
            results=results,
        )
        await self._audit.log_event(
            entity_type=AUDIT_ENTITY_PATIENT_SEARCH,
            entity_id=str(search.search_id),
            action=AUDIT_ACTION_PATIENT_SEARCH,
            actor_id=actor.actor_id,
            actor_role=actor.actor_role,
            reason_for_change=PATIENT_SEARCH_REASON,
            payload_snapshot=PatientSearchAuditSnapshot(
                search=search.model_dump(mode="json", exclude={"results"}),
                reused_nct_ids=[match.summary.nct_id for match in plan.reused],
                evaluated_nct_ids=[match.nct_id for match in evaluated],
                not_evaluated_nct_ids=beyond_cap,
                result_nct_ids=[result.nct_id for result in results],
            ).model_dump(mode="json"),
        )
        logger.info(
            "patient_search.completed",
            extra={
                "patient_id": search.patient_id,
                "patient_search_id": str(search.search_id),
                "patient_search_candidates": search.candidate_total,
                "patient_search_reused": search.reused_count,
                "patient_search_evaluated": search.evaluated_count,
                "patient_search_failed": len(search.failed),
                "patient_search_not_evaluated": search.not_evaluated_count,
                "patient_search_results": len(search.results),
                "patient_search_ranking_applied": search.ranking_applied,
                "patient_search_latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return search

    async def _nearby_sites(
        self, location: PatientLocation, study_ids: Sequence[uuid.UUID], *, radius_miles: float
    ) -> list[NearbySites]:
        """Each trial's recruiting sites around the patient (US-3.2), from one read of each."""
        if not study_ids:
            return []
        sites = await self._studies.list_sites_for_studies(study_ids)
        zip_codes: set[str] = set()
        for study_sites in sites.values():
            zip_codes |= zip_codes_to_look_up(study_sites, location.zip_code)
        zip_centres = await self._zip_centroids.find_by_zip_codes(zip_codes)
        point, _ = resolve_patient_location(
            location.latitude, location.longitude, location.zip_code, zip_centres
        )
        return [
            select_nearby_sites(
                sites[study_id],
                point,
                radius_miles=radius_miles,
                recruiting_only=True,
                zip_centres=zip_centres,
            )
            for study_id in study_ids
        ]


def _result(
    match: TrialMatchSummaryRead,
    source: CandidateSource,
    candidate: CandidateTrialRead,
    relevance_rank: int,
    nearby: NearbySites,
) -> PatientSearchResult:
    sites, site_status = nearest_measured_sites(nearby, limit=PATIENT_SEARCH_NEAREST_SITES)
    return PatientSearchResult(
        match_id=match.id,
        nct_id=match.nct_id,
        study_brief_title=match.study_brief_title,
        overall_status=match.overall_status,
        missing_information_flags=list(match.missing_information_flags),
        evaluated_at=match.evaluated_at,
        is_stale=match.is_stale,
        review_status=match.review_status,
        source=source,
        relevance_rank=relevance_rank,
        similarity=candidate.similarity,
        nearest_sites=sites,
        nearest_site_status=site_status,
        sites_distance_unknown_count=sum(
            site.distance_status is DistanceStatus.SITE_LOCATION_UNKNOWN for site in nearby.sites
        ),
    )
