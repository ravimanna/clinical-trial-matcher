"""Candidate-trial retrieval for one patient (US-3.1). Read-only: nothing is stored or audited.

Hard rules first (`app/domain/candidate_trials.py`, over a SQL superset), then similarity
ranking. The patient's query vector exists only for the request.
"""

import logging
import time

from app.clients.embedding_client import EmbeddingClient
from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.domain.candidate_trials import patient_query_text, select_candidate_trials
from app.domain.eligibility_prefilter import RECRUITING_STATUS
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.schemas.candidate_trial import PaginatedCandidateTrialsResponse
from app.schemas.eligibility import PatientClinicalContext

logger = logging.getLogger(__name__)


class CandidateTrialService:
    def __init__(
        self,
        synthetic_patient_repository: SyntheticPatientRepository,
        study_repository: StudyRepository,
        embedding_client: EmbeddingClient | None,
    ) -> None:
        self._patients = synthetic_patient_repository
        self._studies = study_repository
        # None when OPENAI_API_KEY is unset: candidates are still listed, unranked.
        self._embedder = embedding_client

    async def list_candidate_trials(
        self, patient_id: str, *, limit: int = 20, offset: int = 0
    ) -> PaginatedCandidateTrialsResponse:
        started = time.perf_counter()
        patient = await self._patients.get_by_patient_id(patient_id)
        if patient is None:
            raise ResourceNotFoundError(f"Synthetic patient {patient_id} not found.")
        context = PatientClinicalContext.model_validate(patient)

        query_embedding = await self._query_embedding(context)
        records = await self._studies.find_retrieval_candidates(
            recruiting_status=RECRUITING_STATUS,
            patient_age=context.age_years,
            query_embedding=query_embedding,
        )
        candidates = select_candidate_trials(records, context)
        ranked_total = sum(candidate.is_ranked for candidate in candidates)

        logger.info(
            "candidate_trials.listed",
            extra={
                "patient_id": patient_id,
                "candidate_trials_scanned": len(records),
                "candidate_trials_total": len(candidates),
                "candidate_trials_ranked": ranked_total,
                "candidate_trials_ranking_applied": query_embedding is not None,
                "candidate_trials_latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return PaginatedCandidateTrialsResponse(
            items=candidates[offset : offset + limit],
            total=len(candidates),
            limit=limit,
            offset=offset,
            ranked_total=ranked_total,
            ranking_applied=query_embedding is not None,
        )

    async def _query_embedding(self, patient: PatientClinicalContext) -> list[float] | None:
        """The chart as a query vector, or None: ranking is optional, the candidate list is not."""
        if self._embedder is None:
            return None
        try:
            [vector] = await self._embedder.embed_texts([patient_query_text(patient)])
        except ExternalIntegrationError as exc:
            logger.warning(
                "candidate_trials.ranking_skipped",
                extra={
                    "patient_id": patient.patient_id,
                    "candidate_trials_error_code": exc.error_code,
                },
            )
            return None
        return vector
