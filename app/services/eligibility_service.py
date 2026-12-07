"""Single-pair eligibility evaluation and match review (US-2.4).

One evaluation loads the pair and hands it to `MatchEvaluationService`, the decide-then-record
path shared with cohort screening (US-3.3): the decision (including any LLM call) completes before
the first write, and the upsert and the audit row share the caller's transaction, so an upstream
failure leaves neither behind.
"""

import logging
import time
import uuid
from typing import TypeVar

from pydantic import BaseModel

from app.clients.llm_clinical_reasoner import LLMClinicalReasoner
from app.core.exceptions import ResourceNotFoundError
from app.domain.input_fingerprint import (
    changed_since_evaluation,
    criteria_text_sha256,
    record_sha256,
)
from app.repositories.audit_log_repository import AuditLogRepository, verify_entry
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.repositories.trial_match_repository import TrialMatchRepository
from app.schemas.actor_context import ActorContext
from app.schemas.eligibility import (
    EligibilityEvaluateRequest,
    EligibilityStatus,
    PaginatedTrialMatchesResponse,
    PatientClinicalContext,
    StudyEvaluationRecord,
    TrialMatchDetailRead,
    TrialMatchRead,
    TrialMatchSummaryRead,
)
from app.services.match_evaluation_service import MatchEvaluationService, record_from_entry

logger = logging.getLogger(__name__)

RecordT = TypeVar("RecordT", bound=BaseModel)


class EligibilityService:
    def __init__(
        self,
        synthetic_patient_repository: SyntheticPatientRepository,
        study_repository: StudyRepository,
        trial_match_repository: TrialMatchRepository,
        audit_log_repository: AuditLogRepository,
        reasoner: LLMClinicalReasoner | None,
    ) -> None:
        self._patients = synthetic_patient_repository
        self._studies = study_repository
        self._matches = trial_match_repository
        self._audit = audit_log_repository
        # The reasoner is None when OPENAI_API_KEY is unset: listing and pre-filter-only
        # evaluations still work.
        self._evaluations = MatchEvaluationService(
            trial_match_repository, audit_log_repository, reasoner
        )

    async def evaluate_pair(
        self, request: EligibilityEvaluateRequest, actor: ActorContext
    ) -> TrialMatchRead:
        started = time.perf_counter()
        patient = await self._patients.get_by_patient_id(request.patient_id)
        if patient is None:
            raise ResourceNotFoundError(f"Synthetic patient {request.patient_id} not found.")
        study = await self._studies.get_for_evaluation(request.nct_id)
        if study is None:
            raise ResourceNotFoundError(f"Study {request.nct_id} not found.")

        study_record = StudyEvaluationRecord.model_validate(study)
        evaluation = await self._evaluations.decide(
            study_record,
            PatientClinicalContext.model_validate(patient),
            force_llm=request.force_llm,
        )
        result, created = await self._evaluations.record(
            evaluation,
            study_record,
            study_id=study.id,
            synthetic_patient_id=patient.id,
            force_llm=request.force_llm,
            actor=actor,
        )
        logger.info(
            "eligibility.evaluated",
            extra={
                "nct_id": result.nct_id,
                "patient_id": result.patient_id,
                "prefilter_passed": evaluation.prefilter.passed,
                "eligibility_llm_invoked": evaluation.llm_invoked,
                "eligibility_overall_status": result.overall_status.value,
                "trial_match_created": created,
                "eligibility_latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return result

    async def get_match(self, match_id: uuid.UUID) -> TrialMatchDetailRead:
        """One match for review: the inputs as the evaluation saw them, and what changed since."""
        match = await self._matches.get_detail(match_id)
        if match is None:
            raise ResourceNotFoundError(f"Trial match {match_id} not found.")
        chart, chart_verified = await self._resolve_version(
            match.evaluated_patient_audit_entry_id,
            match.evaluated_patient_sha256,
            PatientClinicalContext,
        )
        study, study_verified = await self._resolve_version(
            match.evaluated_study_audit_entry_id,
            match.evaluated_study_sha256,
            StudyEvaluationRecord,
        )
        current_chart = record_sha256(
            PatientClinicalContext.model_validate(match.synthetic_patient)
        )
        current_study = record_sha256(StudyEvaluationRecord.model_validate(match.study))
        current_criteria = criteria_text_sha256(match.study.eligibility_criteria_raw or "")
        return TrialMatchDetailRead.model_validate(match).model_copy(
            update={
                "evaluated_patient_chart": chart,
                "evaluated_patient_chart_verified": chart_verified,
                "evaluated_study": study,
                "evaluated_study_verified": study_verified,
                "criteria_changed_since_evaluation": changed_since_evaluation(
                    match.evaluated_criteria_sha256, current_criteria
                ),
                "patient_chart_changed_since_evaluation": changed_since_evaluation(
                    match.evaluated_patient_sha256, current_chart
                ),
                "study_changed_since_evaluation": changed_since_evaluation(
                    match.evaluated_study_sha256, current_study
                ),
            }
        )

    async def _resolve_version(
        self, entry_id: uuid.UUID | None, fingerprint: str | None, model: type[RecordT]
    ) -> tuple[RecordT | None, bool]:
        """The referenced record, and whether the entry and the fingerprint both check out."""
        if entry_id is None:
            return None, False
        entry = await self._audit.get_event(entry_id)
        record = record_from_entry(entry, model) if entry is not None else None
        if entry is None or record is None:
            return None, False
        return record, verify_entry(entry) and record_sha256(record) == fingerprint

    async def list_matches(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        patient_id: str | None = None,
        nct_id: str | None = None,
        overall_status: EligibilityStatus | None = None,
    ) -> PaginatedTrialMatchesResponse:
        items, total = await self._matches.list_matches(
            limit=limit,
            offset=offset,
            patient_id=patient_id,
            nct_id=nct_id,
            overall_status=overall_status,
        )
        return PaginatedTrialMatchesResponse(
            items=[TrialMatchSummaryRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )
