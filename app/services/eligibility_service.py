"""Single-pair eligibility evaluation and match listing (US-2.4).

One evaluation: deterministic pre-filter (US-2.2) → LLM clause reasoning (US-2.3, skipped when the
pre-filter fails unless `force_llm`, and always skipped when the trial has no criteria text) →
upsert the pair's `TrialMatch` → append a `MATCH_EVALUATED` audit entry. The upsert and the audit
row share the caller's transaction, so an upstream failure leaves neither behind.
"""

import logging
import time
from datetime import UTC, datetime

from app.clients.llm_clinical_reasoner import SOURCE_NAME as LLM_SOURCE_NAME
from app.clients.llm_clinical_reasoner import UNAVAILABLE as LLM_UNAVAILABLE
from app.clients.llm_clinical_reasoner import LLMClinicalReasoner
from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.repositories.trial_match_repository import TrialMatchRepository
from app.schemas.actor_context import ActorContext
from app.schemas.eligibility import (
    CRITERIA_UNAVAILABLE_FLAG,
    EligibilityEvaluateRequest,
    EligibilityStatus,
    PaginatedTrialMatchesResponse,
    PatientClinicalContext,
    PreFilterResult,
    TrialClinicalAssessment,
    TrialCriteriaContext,
    TrialMatchRead,
    TrialMatchSummaryRead,
    TrialMatchUpsertInput,
)
from app.services.eligibility_prefilter import evaluate_prefilter

logger = logging.getLogger(__name__)

AUDIT_ENTITY_TRIAL_MATCH = "trial_match"
AUDIT_ACTION_MATCH_EVALUATED = "MATCH_EVALUATED"
PREFILTER_ONLY_REASON = "Eligibility evaluation: deterministic pre-filter exclusion"
MISSING_DEMOGRAPHICS_REASON = "Eligibility evaluation: restricted demographics not recorded"
CRITERIA_UNAVAILABLE_REASON = "Eligibility evaluation: trial has no eligibility criteria text"
LLM_REASON = "Eligibility evaluation: LLM clause reasoning"
FORCED_LLM_REASON = "Eligibility evaluation: LLM clause reasoning forced past pre-filter"


def _reasons_text(prefilter: PreFilterResult) -> str:
    return ", ".join(reason.value for reason in prefilter.exclusion_reasons)


def _missing_demographic_flags(prefilter: PreFilterResult) -> list[str]:
    return [missing.flag for missing in prefilter.missing_demographics]


def _deterministic_assessment(
    prefilter: PreFilterResult, *, criteria_available: bool
) -> tuple[TrialClinicalAssessment, str]:
    """The verdict when no LLM runs, and the audit reason explaining why none did."""
    if prefilter.excluded:
        status = EligibilityStatus.INELIGIBLE
        rationale = f"Excluded by the deterministic pre-filter: {_reasons_text(prefilter)}."
        reason = PREFILTER_ONLY_REASON
    elif prefilter.missing_demographics:
        status = EligibilityStatus.POTENTIALLY_ELIGIBLE
        rationale = (
            "The trial restricts on demographics the chart does not record, so clause reasoning "
            "was skipped. Record them and re-evaluate."
        )
        reason = MISSING_DEMOGRAPHICS_REASON
    else:
        status = EligibilityStatus.POTENTIALLY_ELIGIBLE
        rationale = (
            "The trial publishes no eligibility criteria text, so only the hard status, age "
            "and sex rules could be checked."
        )
        reason = CRITERIA_UNAVAILABLE_REASON
    flags = _missing_demographic_flags(prefilter)
    if not criteria_available and not prefilter.excluded:
        flags.append(CRITERIA_UNAVAILABLE_FLAG)
    # No model produced this verdict, so there is no model-reported confidence. The flags are
    # applied with model_copy: re-validating would lift a hard-rule INELIGIBLE to
    # POTENTIALLY_ELIGIBLE, and the guardrail's purpose (never a false ELIGIBLE) is moot here.
    assessment = TrialClinicalAssessment(overall_status=status, summary_rationale=rationale)
    return assessment.model_copy(update={"missing_information_flags": flags}), reason


def flag_missing_demographics(
    assessment: TrialClinicalAssessment, prefilter: PreFilterResult
) -> TrialClinicalAssessment:
    """Add "not recorded" flags for restricted demographics the chart lacks.

    Re-validates, so the assessment's own guardrail caps an LLM ELIGIBLE at POTENTIALLY_ELIGIBLE:
    the missing-data rule is expressed once, in `TrialClinicalAssessment`.
    """
    new_flags = [
        flag
        for flag in _missing_demographic_flags(prefilter)
        if flag not in assessment.missing_information_flags
    ]
    if not new_flags:
        return assessment
    return TrialClinicalAssessment.model_validate(
        assessment.model_dump()
        | {"missing_information_flags": [*assessment.missing_information_flags, *new_flags]}
    )


def hold_prefilter_exclusion(
    assessment: TrialClinicalAssessment, prefilter: PreFilterResult
) -> TrialClinicalAssessment:
    """A failed hard rule always wins over the LLM verdict, even under `force_llm`.

    `force_llm` buys the clause-level analysis, never an override: storing ELIGIBLE for, say, a
    male patient in a female-only study would be a false positive in the audit record.
    """
    if not prefilter.excluded:
        return assessment
    return assessment.model_copy(
        update={
            "overall_status": EligibilityStatus.INELIGIBLE,
            "summary_rationale": (
                f"Held INELIGIBLE by the deterministic pre-filter ({_reasons_text(prefilter)}). "
                f"LLM rationale: {assessment.summary_rationale}"
            ),
        }
    )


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

        prefilter = evaluate_prefilter(study, patient)
        # Without criteria text the model has nothing to judge, and an empty clause list would
        # only ever be capped; skipping saves the call and states the real reason.
        criteria_available = bool((study.eligibility_criteria_raw or "").strip())
        llm_invoked = (prefilter.passed or request.force_llm) and criteria_available
        if llm_invoked:
            reasoner = self._require_reasoner()
            assessment = await reasoner.assess(
                TrialCriteriaContext.model_validate(study),
                PatientClinicalContext.model_validate(patient),
            )
            # Order matters: flagging re-validates (which may lift INELIGIBLE without a violated
            # clause), so the hard-rule hold must come last.
            assessment = flag_missing_demographics(assessment, prefilter)
            assessment = hold_prefilter_exclusion(assessment, prefilter)
            llm_model: str | None = reasoner.model
            reason = LLM_REASON if prefilter.passed else FORCED_LLM_REASON
        else:
            assessment, reason = _deterministic_assessment(
                prefilter, criteria_available=criteria_available
            )
            llm_model = None

        match, created = await self._matches.upsert_match(
            TrialMatchUpsertInput(
                synthetic_patient_id=patient.id,
                study_id=study.id,
                prefilter_passed=prefilter.passed,
                prefilter_exclusion_reasons=[r.value for r in prefilter.exclusion_reasons],
                **assessment.model_dump(mode="json"),
                llm_model=llm_model,
                force_llm=request.force_llm,
                evaluated_at=datetime.now(UTC),
            )
        )
        result = TrialMatchRead.model_validate(match)
        await self._audit.log_event(
            entity_type=AUDIT_ENTITY_TRIAL_MATCH,
            entity_id=f"{result.patient_id}:{result.nct_id}",
            action=AUDIT_ACTION_MATCH_EVALUATED,
            actor_id=actor.actor_id,
            actor_role=actor.actor_role,
            reason_for_change=reason,
            payload_snapshot=result.model_dump(mode="json"),
        )
        logger.info(
            "eligibility.evaluated",
            extra={
                "nct_id": result.nct_id,
                "patient_id": result.patient_id,
                "prefilter_passed": prefilter.passed,
                "eligibility_llm_invoked": llm_invoked,
                "eligibility_overall_status": result.overall_status.value,
                "trial_match_created": created,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return result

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
