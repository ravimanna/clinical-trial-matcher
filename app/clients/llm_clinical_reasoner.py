"""OpenAI structured-output client for clause-by-clause eligibility reasoning (US-2.3).

The model's reply is parsed straight into `TrialClinicalAssessment`, whose validator applies the
deterministic clinical-safety guardrail, so no unchecked LLM verdict ever leaves this module.

Retries are the OpenAI SDK's own bounded exponential backoff (`max_retries` on the injected
`AsyncOpenAI`); anything that still fails is mapped to one of three error codes:

- `OPENAI_UNAVAILABLE`: timeouts, connection errors, 5xx, and transient 429 rate limits.
- `OPENAI_REQUEST_REJECTED`: non-retryable statuses (auth, bad request, exhausted quota).
- `OPENAI_INVALID_RESPONSE`: refusals, truncation, or output that fails the schema.
"""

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
    PatientClinicalContext,
    TrialClinicalAssessment,
    TrialCriteriaContext,
)

logger = logging.getLogger(__name__)

SOURCE_NAME = "OpenAI"
UNAVAILABLE = "OPENAI_UNAVAILABLE"
REQUEST_REJECTED = "OPENAI_REQUEST_REJECTED"
INVALID_RESPONSE = "OPENAI_INVALID_RESPONSE"
# OpenAI also answers 429 when the account is out of credit; retrying that can never succeed.
_PERMANENT_RATE_LIMIT_CODE = "insufficient_quota"

_SYSTEM_PROMPT = """\
You are a clinical research coordinator screening one patient for one clinical trial.

Input: a JSON object with "trial" (including free-text "eligibility_criteria_raw") and "patient"
(demographics, conditions, biomarkers, lab_results, medications, ecog_performance_status).

Instructions:
1. Decompose the eligibility criteria into atomic clauses. Evaluate every inclusion clause and
   every exclusion clause separately; quote each as criterion_text.
2. For each clause, cite the exact chart evidence in patient_evidence (e.g. "lab_results:
   Hemoglobin 13.1 g/dL", "biomarkers: HER2 POSITIVE", "ecog_performance_status: 1"). If the
   chart has nothing relevant, write exactly "Not documented in chart".
3. Status per clause:
   - SATISFIED: inclusion clause met, or exclusion clause clearly not met, per the chart.
   - VIOLATED: inclusion clause clearly not met, or exclusion clause met, per the chart.
   - UNKNOWN_NEEDS_LABS: the deciding lab, imaging, test, or history is absent from the chart.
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


class _ReasoningRequest(BaseModel):
    trial: TrialCriteriaContext
    patient: PatientClinicalContext


def _build_user_payload(trial: TrialCriteriaContext, patient: PatientClinicalContext) -> str:
    return _ReasoningRequest(trial=trial, patient=patient).model_dump_json()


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
            assessment = await self._request_assessment(trial, patient)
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
                "latency_ms": _elapsed_ms(started),
            },
        )
        return assessment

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
