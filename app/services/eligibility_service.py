"""Single-pair eligibility evaluation and match review (US-2.4).

One evaluation: deterministic pre-filter (US-2.2) → LLM clause reasoning (US-2.3, skipped when the
pre-filter fails unless `force_llm`, and always skipped when the trial has no criteria text) →
final verdict (`app/domain/eligibility_verdict.py`) → upsert the pair's `TrialMatch` → append a
`MATCH_EVALUATED` audit entry. The decision (including any LLM call) completes before the first
write, and the upsert and the audit row share the caller's transaction, so an upstream failure
leaves neither behind.
"""

import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.clients.llm_clinical_reasoner import SOURCE_NAME as LLM_SOURCE_NAME
from app.clients.llm_clinical_reasoner import UNAVAILABLE as LLM_UNAVAILABLE
from app.clients.llm_clinical_reasoner import LLMClinicalReasoner
from app.core.audit_events import (
    AUDIT_ACTION_MATCH_EVALUATED,
    AUDIT_ACTION_PATIENT_SEEDED,
    AUDIT_ACTION_STUDY_INGESTED,
    AUDIT_ENTITY_STUDY,
    AUDIT_ENTITY_SYNTHETIC_PATIENT,
    AUDIT_ENTITY_TRIAL_MATCH,
)
from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.domain.eligibility_criteria import criteria_text_sha256, split_eligibility_criteria
from app.domain.eligibility_prefilter import evaluate_prefilter
from app.domain.eligibility_verdict import (
    FORCED_LLM_REASON,
    LLM_REASON,
    deterministic_assessment,
    finalize_llm_assessment,
)
from app.models.audit_log import AuditLog
from app.models.study import Study
from app.models.synthetic_patient import SyntheticPatient
from app.repositories.audit_log_repository import (
    AuditLogRepository,
    compute_payload_sha256,
    verify_entry,
)
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.repositories.trial_match_repository import TrialMatchRepository
from app.schemas.actor_context import ActorContext
from app.schemas.eligibility import (
    EligibilityEvaluateRequest,
    EligibilityEvaluation,
    EligibilityStatus,
    PaginatedTrialMatchesResponse,
    PatientClinicalContext,
    StudyEvaluationRecord,
    TrialCriteriaContext,
    TrialMatchDetailRead,
    TrialMatchRead,
    TrialMatchSummaryRead,
    TrialMatchUpsertInput,
)

logger = logging.getLogger(__name__)

RecordT = TypeVar("RecordT", bound=BaseModel)


def record_sha256(record: BaseModel) -> str:
    """Digest of exactly the data an evaluation used (canonical JSON, as the ledger hashes)."""
    return compute_payload_sha256(record.model_dump(mode="json"))


def _record_from_entry(entry: AuditLog, model: type[RecordT]) -> RecordT | None:
    """The record an evaluation would have used, rebuilt from an audit entry's snapshot."""
    try:
        return model.model_validate(entry.payload_snapshot)
    except ValidationError:
        return None


def _changed(evaluated_sha256: str | None, current_sha256: str) -> bool | None:
    return None if evaluated_sha256 is None else current_sha256 != evaluated_sha256


def _evaluated_criteria_record(trial: TrialCriteriaContext) -> dict[str, Any]:
    """What the model was asked, frozen with the match: the numbered items it had to answer, or
    the raw text when the criteria could not be numbered, plus a digest of the source text.

    Called only when the model ran, so the trial always has criteria text here.
    """
    raw = trial.eligibility_criteria_raw or ""
    return {
        "evaluated_criteria": [item.model_dump(mode="json") for item in trial.criteria],
        "evaluated_criteria_raw": None if trial.criteria else raw,
        "evaluated_criteria_sha256": criteria_text_sha256(raw),
    }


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
        # None when OPENAI_API_KEY is unset: listing and pre-filter-only evaluations still work.
        self._reasoner = reasoner

    async def evaluate_pair(
        self, request: EligibilityEvaluateRequest, actor: ActorContext
    ) -> TrialMatchRead:
        started = time.perf_counter()
        patient = await self._patients.get_by_patient_id(request.patient_id)
        if patient is None:
            raise ResourceNotFoundError(f"Synthetic patient {request.patient_id} not found.")
        study = await self._studies.get_by_nct_id(request.nct_id)
        if study is None:
            raise ResourceNotFoundError(f"Study {request.nct_id} not found.")

        study_record = StudyEvaluationRecord.model_validate(study)
        evaluation = await self._decide(study_record, patient, force_llm=request.force_llm)
        result, created = await self._record(
            evaluation, study_record, study, patient, force_llm=request.force_llm, actor=actor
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
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return result

    async def _decide(
        self, study: StudyEvaluationRecord, patient: SyntheticPatient, *, force_llm: bool
    ) -> EligibilityEvaluation:
        """The verdict for one pair. Reads and writes nothing; may call the LLM."""
        patient_context = PatientClinicalContext.model_validate(patient)
        prefilter = evaluate_prefilter(study, patient_context)
        # Without criteria text the model has nothing to judge, and an empty clause list would
        # only ever be capped; skipping saves the call and states the real reason.
        criteria_available = bool((study.eligibility_criteria_raw or "").strip())
        llm_invoked = (prefilter.passed or force_llm) and criteria_available
        if not llm_invoked:
            assessment, reason = deterministic_assessment(
                prefilter, criteria_available=criteria_available
            )
            # No model ran, so no criteria were evaluated.
            return EligibilityEvaluation(
                prefilter=prefilter,
                patient_context=patient_context,
                assessment=assessment,
                llm_invoked=False,
                reason_for_change=reason,
            )

        reasoner = self._require_reasoner()
        trial = TrialCriteriaContext.model_validate(study.model_dump()).model_copy(
            update={"criteria": split_eligibility_criteria(study.eligibility_criteria_raw)}
        )
        assessment = await reasoner.assess(trial, patient_context)
        return EligibilityEvaluation(
            prefilter=prefilter,
            patient_context=patient_context,
            assessment=finalize_llm_assessment(assessment, prefilter),
            llm_invoked=True,
            llm_model=reasoner.model,
            reason_for_change=LLM_REASON if prefilter.passed else FORCED_LLM_REASON,
            **_evaluated_criteria_record(trial),
        )

    async def _record(
        self,
        evaluation: EligibilityEvaluation,
        study_record: StudyEvaluationRecord,
        study: Study,
        patient: SyntheticPatient,
        *,
        force_llm: bool,
        actor: ActorContext,
    ) -> tuple[TrialMatchRead, bool]:
        """Upsert the pair's match and append its `MATCH_EVALUATED` entry, in one transaction."""
        # Every evaluation, hard-rule-only included, records the chart and trial versions it
        # used: a hard-rule verdict depends on age, sex and trial status just as much.
        input_versions = await self._input_versions(evaluation.patient_context, study_record)
        match, created = await self._matches.upsert_match(
            TrialMatchUpsertInput(
                synthetic_patient_id=patient.id,
                study_id=study.id,
                prefilter_passed=evaluation.prefilter.passed,
                prefilter_exclusion_reasons=[
                    r.value for r in evaluation.prefilter.exclusion_reasons
                ],
                **evaluation.assessment.model_dump(mode="json"),
                llm_model=evaluation.llm_model,
                force_llm=force_llm,
                evaluated_at=datetime.now(UTC),
                evaluated_criteria=evaluation.evaluated_criteria,
                evaluated_criteria_raw=evaluation.evaluated_criteria_raw,
                evaluated_criteria_sha256=evaluation.evaluated_criteria_sha256,
                **input_versions,
            )
        )
        result = TrialMatchRead.model_validate(match)
        await self._audit.log_event(
            entity_type=AUDIT_ENTITY_TRIAL_MATCH,
            entity_id=f"{result.patient_id}:{result.nct_id}",
            action=AUDIT_ACTION_MATCH_EVALUATED,
            actor_id=actor.actor_id,
            actor_role=actor.actor_role,
            reason_for_change=evaluation.reason_for_change,
            payload_snapshot=result.model_dump(mode="json"),
        )
        return result, created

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
                "criteria_changed_since_evaluation": _changed(
                    match.evaluated_criteria_sha256, current_criteria
                ),
                "patient_chart_changed_since_evaluation": _changed(
                    match.evaluated_patient_sha256, current_chart
                ),
                "study_changed_since_evaluation": _changed(
                    match.evaluated_study_sha256, current_study
                ),
            }
        )

    async def _input_versions(
        self, patient: PatientClinicalContext, study: StudyEvaluationRecord
    ) -> dict[str, Any]:
        patient_entry, patient_sha = await self._version_reference(
            patient, AUDIT_ENTITY_SYNTHETIC_PATIENT, patient.patient_id, AUDIT_ACTION_PATIENT_SEEDED
        )
        study_entry, study_sha = await self._version_reference(
            study, AUDIT_ENTITY_STUDY, study.nct_id, AUDIT_ACTION_STUDY_INGESTED
        )
        return {
            "evaluated_patient_audit_entry_id": patient_entry,
            "evaluated_patient_sha256": patient_sha,
            "evaluated_study_audit_entry_id": study_entry,
            "evaluated_study_sha256": study_sha,
        }

    async def _version_reference(
        self, used: BaseModel, entity_type: str, entity_id: str, action: str
    ) -> tuple[uuid.UUID | None, str]:
        """Point the match at the ledger entry holding the version of `used` it relied on.

        The latest entry is that version unless a re-seed / re-ingest committed between reading
        the row and this lookup; the digest comparison catches that, and the reference is then
        left empty rather than pointing at the wrong version.
        """
        fingerprint = record_sha256(used)
        entry = await self._audit.latest_event(
            entity_type=entity_type, entity_id=entity_id, action=action
        )
        rebuilt = _record_from_entry(entry, type(used)) if entry is not None else None
        if entry is None or rebuilt is None or record_sha256(rebuilt) != fingerprint:
            logger.warning(
                "eligibility.input_version_unreferenced",
                extra={
                    "reference_entity_type": entity_type,
                    "reference_entity_id": entity_id,
                    "reference_audit_entry_found": entry is not None,
                },
            )
            return None, fingerprint
        return entry.id, fingerprint

    async def _resolve_version(
        self, entry_id: uuid.UUID | None, fingerprint: str | None, model: type[RecordT]
    ) -> tuple[RecordT | None, bool]:
        """The referenced record, and whether the entry and the fingerprint both check out."""
        if entry_id is None:
            return None, False
        entry = await self._audit.get_event(entry_id)
        record = _record_from_entry(entry, model) if entry is not None else None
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

    def _require_reasoner(self) -> LLMClinicalReasoner:
        if self._reasoner is None:
            raise ExternalIntegrationError(
                f"{LLM_SOURCE_NAME} is not configured (OPENAI_API_KEY is unset).",
                error_code=LLM_UNAVAILABLE,
            )
        return self._reasoner
