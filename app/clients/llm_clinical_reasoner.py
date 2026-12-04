"""OpenAI structured-output client for clause-by-clause eligibility reasoning (US-2.3).

The model's reply is parsed straight into `TrialClinicalAssessment`, whose validator applies the
deterministic clinical-safety guardrail, so no unchecked LLM verdict ever leaves this module.

Retries are the OpenAI SDK's own bounded exponential backoff (`max_retries` on the injected
`AsyncOpenAI`); anything that still fails is mapped to one of three error codes:

- `OPENAI_UNAVAILABLE`: timeouts, connection errors, 5xx, and transient 429 rate limits.
- `OPENAI_REQUEST_REJECTED`: non-retryable statuses (auth, bad request, exhausted quota).
- `OPENAI_INVALID_RESPONSE`: refusals, truncation, or output that fails the schema.
"""

import json
import logging
import time

from openai import (
    APIConnectionError,
    APIResponseValidationError,
    APIStatusError,
    AsyncOpenAI,
    ContentFilterFinishReasonError,
    InternalServerError,
    LengthFinishReasonError,
    RateLimitError,
)
from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel, ValidationError

from app.core.config import get_settings
from app.core.exceptions import ExternalIntegrationError
from app.schemas.eligibility import (
    CLAUSE_COVERAGE_FLAGS,
    CRITERIA_NOT_NUMBERED_FLAG,
    NOT_DOCUMENTED_EVIDENCE,
    ClauseEvaluation,
    CriterionItem,
    EligibilityStatus,
    PatientClinicalContext,
    TrialClinicalAssessment,
    TrialCriteriaContext,
    criteria_not_evaluated_flag,
)

logger = logging.getLogger(__name__)

SOURCE_NAME = "OpenAI"
UNAVAILABLE = "OPENAI_UNAVAILABLE"
REQUEST_REJECTED = "OPENAI_REQUEST_REJECTED"
INVALID_RESPONSE = "OPENAI_INVALID_RESPONSE"
# OpenAI also answers 429 when the account is out of credit; retrying that can never succeed.
_PERMANENT_RATE_LIMIT_CODE = "insufficient_quota"

_SYSTEM_PROMPT = f"""\
You are a clinical research coordinator screening one patient for one clinical trial.

Input: a JSON object with "trial" and "patient" (demographics, conditions, biomarkers,
lab_results, medications, ecog_performance_status). The trial's eligibility criteria arrive
either as "criteria", a numbered list of items ({{criterion_id, clause_type, text}}), or, when
they could not be numbered, as free-text "eligibility_criteria_raw".

Instructions:
1. When "criteria" is given, evaluate EVERY item: return at least one clause per criterion_id,
   set criterion_id and clause_type from the item, and quote the item (or the part judged) as
   criterion_text. An item with several conditions may become several clauses sharing its
   criterion_id. Skipping an item is an error. With free-text criteria instead, decompose them
   into atomic inclusion and exclusion clauses and set criterion_id to null.
2. For each clause, cite the exact chart evidence in patient_evidence (e.g. "lab_results:
   Hemoglobin 13.1 g/dL", "biomarkers: HER2 POSITIVE", "ecog_performance_status: 1"). If the
   chart has nothing relevant, write exactly "{NOT_DOCUMENTED_EVIDENCE}".
3. Status per clause:
   - SATISFIED: inclusion clause met, or exclusion clause clearly not met, per the chart.
   - VIOLATED: inclusion clause clearly not met, or exclusion clause met, per the chart.
   - UNKNOWN_NEEDS_LABS: the deciding lab, imaging, test, or history is absent from the chart.
   SATISFIED and VIOLATED require cited chart evidence. A clause whose evidence is
   "{NOT_DOCUMENTED_EVIDENCE}" is always UNKNOWN_NEEDS_LABS (it is corrected to that if not).
4. For every UNKNOWN_NEEDS_LABS clause, add a short name of the missing item to
   missing_information_flags (e.g. "LVEF / Echocardiogram", "Brain MRI").
5. Never guess, infer, or assume values that are not recorded in the chart. Absence of a record
   is not evidence of a normal result.
6. overall_status: INELIGIBLE if any clause is VIOLATED; POTENTIALLY_ELIGIBLE if any clause is
   UNKNOWN_NEEDS_LABS; ELIGIBLE only if every clause is SATISFIED and you evaluated at least
   one inclusion and one exclusion clause.
7. model_reported_confidence is your confidence (0.0-1.0) in overall_status.
8. summary_rationale is two or three sentences for a clinician.
"""


def _build_user_payload(trial: TrialCriteriaContext, patient: PatientClinicalContext) -> str:
    # Numbered items replace the raw text, never both: the model answers exactly what is checked.
    omit = {"eligibility_criteria_raw"} if trial.criteria else {"criteria"}
    return json.dumps(
        {
            "trial": trial.model_dump(mode="json", exclude=omit),
            "patient": patient.model_dump(mode="json"),
        },
        ensure_ascii=False,
    )


def _normalized_id(criterion_id: str | None) -> str | None:
    return criterion_id.strip().upper() if criterion_id else None


def _unanswered(
    criteria: list[CriterionItem], clauses: list[ClauseEvaluation]
) -> list[CriterionItem]:
    answered = {_normalized_id(clause.criterion_id) for clause in clauses}
    return [item for item in criteria if item.criterion_id not in answered]


def _with_flags(assessment: TrialClinicalAssessment, flags: list[str]) -> TrialClinicalAssessment:
    """Append flags and re-validate, so the assessment's own guardrail applies the cap."""
    new = [flag for flag in flags if flag not in assessment.missing_information_flags]
    if not new:
        return assessment
    return TrialClinicalAssessment.model_validate(
        assessment.model_dump()
        | {"missing_information_flags": [*assessment.missing_information_flags, *new]}
    )


_COVERAGE_FLAGS = frozenset(CLAUSE_COVERAGE_FLAGS.values())


def _model_claim(assessment: TrialClinicalAssessment) -> tuple[EligibilityStatus, list[str]]:
    """The model's own verdict and flags, before the clause-type coverage cap.

    A partial pass (e.g. only inclusion items) gets that cap and its flag from the guardrail.
    Once the follow-up fills the gap, both are stale: drop them and let re-validation decide
    again from the merged clauses. The cap fires only on an ELIGIBLE claim with no other flags,
    so its presence means the model claimed ELIGIBLE.
    """
    flags = [f for f in assessment.missing_information_flags if f not in _COVERAGE_FLAGS]
    capped = len(flags) != len(assessment.missing_information_flags)
    return (EligibilityStatus.ELIGIBLE if capped else assessment.overall_status), flags


def _merge_follow_up(
    first: TrialClinicalAssessment,
    follow_up: TrialClinicalAssessment,
    asked: list[CriterionItem],
) -> TrialClinicalAssessment:
    """Add the follow-up's answers for the skipped items; re-validate to recompute the verdict."""
    asked_ids = {item.criterion_id for item in asked}
    added = [
        clause
        for clause in follow_up.clause_evaluations
        if _normalized_id(clause.criterion_id) in asked_ids
    ]
    first_status, flags = _model_claim(first)
    _, follow_up_flags = _model_claim(follow_up)
    flags += [flag for flag in follow_up_flags if flag not in flags]
    confidences = [
        c
        for c in (first.model_reported_confidence, follow_up.model_reported_confidence)
        if c is not None
    ]
    return TrialClinicalAssessment.model_validate(
        {
            # The follow-up saw only the skipped items, so its overall verdict is not a verdict
            # on the patient (and may reflect answers to items it was not asked, dropped above).
            # Its kept clauses act through the guardrail, which can only lower this.
            "overall_status": first_status,
            "model_reported_confidence": min(confidences) if confidences else None,
            "summary_rationale": (
                f"{first.summary_rationale} Follow-up on criteria skipped in the first pass "
                f"({', '.join(sorted(asked_ids))}): {follow_up.summary_rationale}"
            ),
            "clause_evaluations": [
                *(c.model_dump() for c in first.clause_evaluations),
                *(c.model_dump() for c in added),
            ],
            "missing_information_flags": flags,
        }
    )


class _Coverage(BaseModel):
    criteria: int = 0
    retried: int = 0
    unevaluated: int = 0


def _classify_status_error(exc: APIStatusError) -> str:
    if isinstance(exc, InternalServerError):
        return UNAVAILABLE
    if isinstance(exc, RateLimitError):
        return REQUEST_REJECTED if exc.code == _PERMANENT_RATE_LIMIT_CODE else UNAVAILABLE
    return REQUEST_REJECTED


class LLMClinicalReasoner:
    """Judges a patient chart against a trial's criteria, clause by clause, via OpenAI."""

    def __init__(self, openai_client: AsyncOpenAI, *, model: str | None = None) -> None:
        self._client = openai_client
        self._model = model or get_settings().OPENAI_ELIGIBILITY_MODEL

    @property
    def model(self) -> str:
        """The model that produces every assessment (persisted alongside it for provenance)."""
        return self._model

    async def assess(
        self, trial: TrialCriteriaContext, patient: PatientClinicalContext
    ) -> TrialClinicalAssessment:
        started = time.perf_counter()
        try:
            assessment, coverage = await self._assess_with_coverage(trial, patient)
        except ExternalIntegrationError as exc:
            logger.warning(
                "clinical_reasoning.failed",
                extra={
                    "nct_id": trial.nct_id,
                    "patient_id": patient.patient_id,
                    "reasoning_model": self._model,
                    "reasoning_error_code": exc.error_code,
                    "latency_ms": _elapsed_ms(started),
                },
            )
            raise

        logger.info(
            "clinical_reasoning.completed",
            extra={
                "nct_id": trial.nct_id,
                "patient_id": patient.patient_id,
                "reasoning_model": self._model,
                "eligibility_overall_status": assessment.overall_status.value,
                "clause_count": len(assessment.clause_evaluations),
                "missing_flag_count": len(assessment.missing_information_flags),
                "criteria_count": coverage.criteria,
                "criteria_retried_count": coverage.retried,
                "criteria_unevaluated_count": coverage.unevaluated,
                "latency_ms": _elapsed_ms(started),
            },
        )
        return assessment

    async def _assess_with_coverage(
        self, trial: TrialCriteriaContext, patient: PatientClinicalContext
    ) -> tuple[TrialClinicalAssessment, _Coverage]:
        """One pass, one follow-up for any numbered item the model skipped, then flag the rest.

        A skipped criterion can be the decisive one (a HER2-negative requirement for a HER2-positive
        patient), and no clause-level rule can see a clause that was never written. Items still
        unanswered are flagged, so the guardrail caps the verdict at POTENTIALLY_ELIGIBLE and the
        reviewer is told exactly which criteria were not checked.
        """
        first = await self._request_assessment(trial, patient)
        if not trial.criteria:
            return _with_flags(first, [CRITERIA_NOT_NUMBERED_FLAG]), _Coverage()

        skipped = _unanswered(trial.criteria, first.clause_evaluations)
        assessment = first
        if skipped:
            try:
                follow_up = await self._request_assessment(
                    trial.model_copy(update={"criteria": skipped}), patient
                )
                assessment = _merge_follow_up(first, follow_up, skipped)
            except ExternalIntegrationError as exc:
                # The first answer is valid; a failed follow-up only leaves items unchecked.
                logger.warning(
                    "clinical_reasoning.coverage_retry_failed",
                    extra={
                        "nct_id": trial.nct_id,
                        "patient_id": patient.patient_id,
                        "reasoning_error_code": exc.error_code,
                    },
                )

        unevaluated = _unanswered(trial.criteria, assessment.clause_evaluations)
        if unevaluated:
            assessment = _with_flags(
                assessment, [criteria_not_evaluated_flag([i.criterion_id for i in unevaluated])]
            )
        return assessment, _Coverage(
            criteria=len(trial.criteria), retried=len(skipped), unevaluated=len(unevaluated)
        )

    async def _request_assessment(
        self, trial: TrialCriteriaContext, patient: PatientClinicalContext
    ) -> TrialClinicalAssessment:
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": _build_user_payload(trial, patient)},
        ]
        try:
            completion = await self._client.chat.completions.parse(
                model=self._model,
                messages=messages,
                response_format=TrialClinicalAssessment,
                temperature=0,
            )
        except APIConnectionError as exc:  # includes APITimeoutError
            raise ExternalIntegrationError(
                f"{SOURCE_NAME} was unreachable or timed out.", error_code=UNAVAILABLE
            ) from exc
        except APIStatusError as exc:
            raise ExternalIntegrationError(
                f"{SOURCE_NAME} rejected the request (HTTP {exc.status_code}).",
                error_code=_classify_status_error(exc),
            ) from exc
        except (
            ValidationError,
            APIResponseValidationError,
            LengthFinishReasonError,
            ContentFilterFinishReasonError,
        ) as exc:
            raise _invalid_response() from exc

        if not completion.choices:
            raise _invalid_response()
        message = completion.choices[0].message
        if message.refusal or message.parsed is None:
            raise _invalid_response()
        return message.parsed


def _invalid_response() -> ExternalIntegrationError:
    return ExternalIntegrationError(
        f"{SOURCE_NAME} returned no valid eligibility assessment.", error_code=INVALID_RESPONSE
    )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)
