"""Clause-by-clause LLM eligibility reasoning and the missing-lab safety guardrail (US-2.3).

No network: every OpenAI call goes through `evals/openai_fakes.py`. All charts are synthetic.
"""

import json
import logging
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.core.exceptions import ExternalIntegrationError
from app.core.logging import StructuredJsonFormatter
from app.schemas.eligibility import (
    CLAUSE_COVERAGE_FLAGS,
    ClauseStatus,
    ClauseType,
    EligibilityStatus,
    PatientClinicalContext,
    TrialClinicalAssessment,
    TrialCriteriaContext,
)
from evals.ctgov_fakes import ScriptedTransport
from evals.openai_fakes import (
    ELIGIBLE_PAYLOAD,
    HER2_EVIDENCE,
    LVEF_CRITERION,
    LVEF_FLAG,
    MISSING_LVEF_PAYLOAD,
    TEST_MODEL,
    assessment_payload,
    chat_completion_response,
    clause_payload,
    fake_reasoner,
    openai_error_response,
)

REASONER_LOGGER = "app.clients.llm_clinical_reasoner"
UPSTREAM_SECRET = "upstream-body-detail-xyz"

CRITERIA = (
    "Inclusion Criteria:\n* HER2-positive breast cancer\n* ECOG 0-1\n* LVEF >= 50%\n\n"
    "Exclusion Criteria:\n* Active CNS metastases"
)

TRIAL = TrialCriteriaContext(
    nct_id="NCT09990001",
    brief_title="Synthetic Study of Drug X in HER2+ Breast Cancer",
    conditions=["HER2-positive Breast Cancer"],
    eligibility_criteria_raw=CRITERIA,
    min_age_years=18,
    max_age_years=75,
    sex="FEMALE",
)

PT_001 = PatientClinicalContext.model_validate(
    {
        "patient_id": "SYNTH-PT-001",
        "age_years": 54,
        "sex": "FEMALE",
        "conditions": [{"display": "Malignant neoplasm of breast, HER2-positive, stage IIIA"}],
        "biomarkers": [{"name": "HER2", "result": "POSITIVE", "value": 3, "unit": "IHC score"}],
        "lab_results": [{"name": "Hemoglobin", "loinc_code": "718-7", "value": 13.1}],
        "medications": ["trastuzumab"],
        "ecog_performance_status": 1,
    }
)
PT_002 = PT_001.model_copy(update={"patient_id": "SYNTH-PT-002", "age_years": 47})

# Clinical values that must never reach a log line.
CLINICAL_SENTINELS = (
    "13.1",
    "HER2",
    "trastuzumab",
    "Malignant neoplasm",
    "Hemoglobin",
    "ECOG 0-1",
    LVEF_CRITERION,
    LVEF_FLAG,
    HER2_EVIDENCE,
)


# --- Safety guardrail (validator) -------------------------------------------------------------


def test_unknown_needs_labs_clause_caps_eligible_to_potentially_eligible() -> None:
    result = TrialClinicalAssessment.model_validate(
        assessment_payload(
            EligibilityStatus.ELIGIBLE, [clause_payload(ClauseStatus.UNKNOWN_NEEDS_LABS)]
        )
    )

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE


def test_missing_information_flag_caps_eligible_to_potentially_eligible() -> None:
    result = TrialClinicalAssessment.model_validate(
        assessment_payload(
            EligibilityStatus.ELIGIBLE, [clause_payload(ClauseStatus.SATISFIED)], [LVEF_FLAG]
        )
    )

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE


@pytest.mark.parametrize(
    "claimed", [EligibilityStatus.ELIGIBLE, EligibilityStatus.POTENTIALLY_ELIGIBLE]
)
def test_violated_clause_forces_ineligible(claimed: EligibilityStatus) -> None:
    clauses = [
        clause_payload(ClauseStatus.SATISFIED),
        clause_payload(ClauseStatus.VIOLATED, "EXCLUSION"),
    ]

    result = TrialClinicalAssessment.model_validate(assessment_payload(claimed, clauses))

    assert result.overall_status is EligibilityStatus.INELIGIBLE


def test_violation_outranks_missing_information() -> None:
    clauses = [
        clause_payload(ClauseStatus.VIOLATED),
        clause_payload(ClauseStatus.UNKNOWN_NEEDS_LABS),
    ]

    result = TrialClinicalAssessment.model_validate(
        assessment_payload(EligibilityStatus.ELIGIBLE, clauses, [LVEF_FLAG])
    )

    assert result.overall_status is EligibilityStatus.INELIGIBLE


def test_all_satisfied_without_flags_preserves_eligible() -> None:
    result = TrialClinicalAssessment.model_validate(ELIGIBLE_PAYLOAD)

    assert result.overall_status is EligibilityStatus.ELIGIBLE
    assert result.missing_information_flags == []


@pytest.mark.parametrize(
    ("clauses", "expected_flags"),
    [
        (
            [],
            [
                CLAUSE_COVERAGE_FLAGS[ClauseType.INCLUSION],
                CLAUSE_COVERAGE_FLAGS[ClauseType.EXCLUSION],
            ],
        ),
        ([clause_payload(ClauseStatus.SATISFIED)], [CLAUSE_COVERAGE_FLAGS[ClauseType.EXCLUSION]]),
        (
            [clause_payload(ClauseStatus.SATISFIED, "EXCLUSION")],
            [CLAUSE_COVERAGE_FLAGS[ClauseType.INCLUSION]],
        ),
    ],
    ids=["no-clauses", "inclusion-only", "exclusion-only"],
)
def test_eligible_without_inclusion_and_exclusion_coverage_is_capped(
    clauses: list[dict[str, Any]], expected_flags: list[str]
) -> None:
    result = TrialClinicalAssessment.model_validate(
        assessment_payload(EligibilityStatus.ELIGIBLE, clauses)
    )

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert result.missing_information_flags == expected_flags


def test_coverage_check_never_lifts_an_ineligible_verdict() -> None:
    # Hard-rule verdicts carry no clauses; the coverage cap must only ever lower ELIGIBLE.
    result = TrialClinicalAssessment.model_validate(
        assessment_payload(EligibilityStatus.INELIGIBLE, [])
    )

    assert result.overall_status is EligibilityStatus.INELIGIBLE
    assert result.missing_information_flags == []


def test_model_reported_confidence_may_be_null() -> None:
    payload = ELIGIBLE_PAYLOAD | {"model_reported_confidence": None}

    assert TrialClinicalAssessment.model_validate(payload).model_reported_confidence is None


@pytest.mark.parametrize(
    "payload",
    [
        assessment_payload(EligibilityStatus.ELIGIBLE, [], model_reported_confidence=1.5),
        assessment_payload(EligibilityStatus.ELIGIBLE, [], verdict_override="ELIGIBLE"),
        assessment_payload(
            EligibilityStatus.ELIGIBLE, [clause_payload(ClauseStatus.SATISFIED, extra="x")]
        ),
        assessment_payload(EligibilityStatus.ELIGIBLE, [clause_payload(ClauseStatus.SATISFIED)])
        | {"summary_rationale": ""},
    ],
    ids=["confidence-out-of-range", "unknown-field", "unknown-clause-field", "empty-rationale"],
)
def test_assessment_contract_rejects_malformed_output(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TrialClinicalAssessment.model_validate(payload)


# --- Reasoner happy paths ---------------------------------------------------------------------


async def test_clear_match_is_eligible_and_request_is_deterministic_and_minimal() -> None:
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert result.overall_status is EligibilityStatus.ELIGIBLE
    assert len(result.clause_evaluations) == 2
    (request,) = transport.requests
    body = json.loads(request.content)
    assert body["model"] == TEST_MODEL
    assert body["temperature"] == 0
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    user_payload = json.loads(body["messages"][1]["content"])
    assert user_payload["trial"]["eligibility_criteria_raw"] == CRITERIA
    assert user_payload["patient"]["patient_id"] == "SYNTH-PT-001"
    # Data minimization: location never leaves the service.
    assert not {"city", "zip_code", "latitude", "longitude"} & user_payload["patient"].keys()


async def test_missing_lvef_is_coerced_to_potentially_eligible() -> None:
    transport = ScriptedTransport(chat_completion_response(MISSING_LVEF_PAYLOAD))

    result = await fake_reasoner(transport).assess(TRIAL, PT_002)

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert result.missing_information_flags == [LVEF_FLAG]


# --- Reasoner failure taxonomy ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("step", "expected_code"),
    [
        (httpx.ReadTimeout("timed out"), "OPENAI_UNAVAILABLE"),
        (httpx.ConnectError("refused"), "OPENAI_UNAVAILABLE"),
        (openai_error_response(500, "server_error", UPSTREAM_SECRET), "OPENAI_UNAVAILABLE"),
        (openai_error_response(429, "rate_limit_exceeded", UPSTREAM_SECRET), "OPENAI_UNAVAILABLE"),
        (
            openai_error_response(429, "insufficient_quota", UPSTREAM_SECRET),
            "OPENAI_REQUEST_REJECTED",
        ),
        (openai_error_response(401, "invalid_api_key", UPSTREAM_SECRET), "OPENAI_REQUEST_REJECTED"),
        (openai_error_response(400, "invalid_request", UPSTREAM_SECRET), "OPENAI_REQUEST_REJECTED"),
        (chat_completion_response(None, refusal="I can't help."), "OPENAI_INVALID_RESPONSE"),
        (chat_completion_response("not json at all"), "OPENAI_INVALID_RESPONSE"),
        (
            chat_completion_response(ELIGIBLE_PAYLOAD | {"model_reported_confidence": 2}),
            "OPENAI_INVALID_RESPONSE",
        ),
        (
            chat_completion_response(ELIGIBLE_PAYLOAD | {"overall_status": "MAYBE"}),
            "OPENAI_INVALID_RESPONSE",
        ),
        (
            chat_completion_response('{"overall_status": "ELIG', finish_reason="length"),
            "OPENAI_INVALID_RESPONSE",
        ),
    ],
    ids=[
        "timeout",
        "connect-error",
        "http-500",
        "http-429-rate-limit",
        "http-429-quota",
        "http-401",
        "http-400",
        "refusal",
        "unparseable",
        "schema-out-of-range",
        "schema-bad-enum",
        "truncated",
    ],
)
async def test_upstream_failures_map_to_external_integration_error(
    step: httpx.Response | Exception, expected_code: str
) -> None:
    transport = ScriptedTransport(step)

    with pytest.raises(ExternalIntegrationError) as caught:
        await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert caught.value.error_code == expected_code
    assert caught.value.message.startswith("OpenAI ")
    assert UPSTREAM_SECRET not in caught.value.message
    assert caught.value.__cause__ is not None or expected_code == "OPENAI_INVALID_RESPONSE"


# --- Log privacy ------------------------------------------------------------------------------


def _leaked_sentinels(records: list[logging.LogRecord]) -> list[str]:
    rendered = "\n".join(StructuredJsonFormatter().format(record) for record in records)
    return [sentinel for sentinel in CLINICAL_SENTINELS if sentinel in rendered]


async def test_success_log_carries_telemetry_but_no_clinical_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=REASONER_LOGGER)
    transport = ScriptedTransport(chat_completion_response(MISSING_LVEF_PAYLOAD))

    await fake_reasoner(transport).assess(TRIAL, PT_002)

    (record,) = [r for r in caplog.records if r.name == REASONER_LOGGER]
    payload = json.loads(StructuredJsonFormatter().format(record))
    assert payload["message"] == "clinical_reasoning.completed"
    assert payload["nct_id"] == "NCT09990001"
    assert payload["patient_id"] == "SYNTH-PT-002"
    assert payload["reasoning_model"] == TEST_MODEL
    assert payload["eligibility_overall_status"] == "POTENTIALLY_ELIGIBLE"
    assert payload["clause_count"] == 2
    assert payload["missing_flag_count"] == 1
    assert payload["latency_ms"] >= 0
    assert _leaked_sentinels([record]) == []


async def test_failure_log_carries_error_code_but_no_clinical_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=REASONER_LOGGER)
    transport = ScriptedTransport(chat_completion_response(None, refusal="I can't help."))

    with pytest.raises(ExternalIntegrationError):
        await fake_reasoner(transport).assess(TRIAL, PT_001)

    (record,) = [r for r in caplog.records if r.name == REASONER_LOGGER]
    payload = json.loads(StructuredJsonFormatter().format(record))
    assert payload["message"] == "clinical_reasoning.failed"
    assert payload["reasoning_error_code"] == "OPENAI_INVALID_RESPONSE"
    assert _leaked_sentinels([record]) == []


def test_privacy_check_detects_a_leaky_log_record() -> None:
    # Negative control: the sentinel scan must catch clinical values smuggled in via `extra`.
    leaky = logging.LogRecord(REASONER_LOGGER, logging.INFO, __file__, 0, "x.done", None, None)
    leaky.lab_value = "Hemoglobin 13.1"

    assert _leaked_sentinels([leaky]) == ["13.1", "Hemoglobin"]
