"""Clause-by-clause LLM eligibility reasoning and the missing-lab safety guardrail (US-2.3).

No network: every OpenAI call goes through `evals/openai_fakes.py`. All charts are synthetic.
"""

import json
import logging
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.clients.llm_clinical_reasoner import _SYSTEM_PROMPT
from app.core.exceptions import ExternalIntegrationError
from app.core.logging import StructuredJsonFormatter
from app.domain.eligibility_criteria import split_eligibility_criteria
from app.schemas.eligibility import (
    CLAUSE_COVERAGE_FLAGS,
    CRITERIA_NOT_NUMBERED_FLAG,
    NOT_DOCUMENTED_EVIDENCE,
    ClauseEvaluation,
    ClauseStatus,
    ClauseType,
    ConditionAnswer,
    EligibilityStatus,
    PatientClinicalContext,
    TrialClinicalAssessment,
    TrialCriteriaContext,
    criteria_not_evaluated_flag,
)
from evals.ctgov_fakes import ScriptedTransport
from evals.openai_fakes import (
    CNS_CLAUSE,
    ECOG_CLAUSE,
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
    criteria=split_eligibility_criteria(CRITERIA),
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


# --- Evidence consistency (clauses decided without chart evidence) ----------------------------

UNDOCUMENTED_VARIANTS = [
    NOT_DOCUMENTED_EVIDENCE,
    "not documented in chart.",
    "  Not Documented In Chart  ",
]


@pytest.mark.parametrize("evidence", UNDOCUMENTED_VARIANTS)
def test_violated_clause_without_evidence_becomes_unknown_not_ineligible(evidence: str) -> None:
    # Live gpt-4o-mini failure: HER2+ patient sunk by a VIOLATED clause citing no evidence.
    clauses = [
        clause_payload(ClauseStatus.SATISFIED),
        clause_payload(ClauseStatus.VIOLATED, "EXCLUSION", patient_evidence=evidence),
    ]

    result = TrialClinicalAssessment.model_validate(
        assessment_payload(EligibilityStatus.INELIGIBLE, clauses)
    )

    assert result.clause_evaluations[1].status is ClauseStatus.UNKNOWN_NEEDS_LABS
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE


@pytest.mark.parametrize("evidence", UNDOCUMENTED_VARIANTS)
def test_satisfied_clause_without_evidence_cannot_support_eligible(evidence: str) -> None:
    clauses = [
        clause_payload(ClauseStatus.SATISFIED),
        clause_payload(ClauseStatus.SATISFIED, "EXCLUSION", patient_evidence=evidence),
    ]

    result = TrialClinicalAssessment.model_validate(
        assessment_payload(EligibilityStatus.ELIGIBLE, clauses)
    )

    assert result.clause_evaluations[1].status is ClauseStatus.UNKNOWN_NEEDS_LABS
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE


def test_evidenced_violation_still_forces_ineligible_alongside_an_unevidenced_one() -> None:
    clauses = [
        clause_payload(ClauseStatus.VIOLATED, patient_evidence="conditions: metastatic"),
        clause_payload(ClauseStatus.VIOLATED, patient_evidence=NOT_DOCUMENTED_EVIDENCE),
    ]

    result = TrialClinicalAssessment.model_validate(
        assessment_payload(EligibilityStatus.INELIGIBLE, clauses)
    )

    assert [c.status for c in result.clause_evaluations] == [
        ClauseStatus.VIOLATED,
        ClauseStatus.UNKNOWN_NEEDS_LABS,
    ]
    assert result.overall_status is EligibilityStatus.INELIGIBLE


def test_evidence_that_merely_mentions_the_marker_is_left_alone() -> None:
    evidence = f"{NOT_DOCUMENTED_EVIDENCE}: brain MRI; conditions: metastatic"
    clauses = [clause_payload(ClauseStatus.VIOLATED, patient_evidence=evidence)]

    result = TrialClinicalAssessment.model_validate(
        assessment_payload(EligibilityStatus.INELIGIBLE, clauses)
    )

    assert result.clause_evaluations[0].status is ClauseStatus.VIOLATED


def test_stored_clause_reads_are_never_rewritten() -> None:
    # Matches already evaluated and audited must read back exactly as stored.
    clause = ClauseEvaluation.model_validate(
        clause_payload(ClauseStatus.VIOLATED, patient_evidence=NOT_DOCUMENTED_EVIDENCE)
    )

    assert clause.status is ClauseStatus.VIOLATED


# --- Reasoner happy paths ---------------------------------------------------------------------


async def test_clear_match_is_eligible_and_request_is_deterministic_and_minimal() -> None:
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert result.overall_status is EligibilityStatus.ELIGIBLE
    assert len(result.clause_evaluations) == 4
    (request,) = transport.requests
    body = json.loads(request.content)
    assert body["model"] == TEST_MODEL
    assert body["temperature"] == 0
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    user_payload = json.loads(body["messages"][1]["content"])
    # Numbered items replace the raw text, so the model answers exactly what is checked.
    assert [c["criterion_id"] for c in user_payload["trial"]["criteria"]] == [
        "I1",
        "I2",
        "I3",
        "E1",
    ]
    assert "eligibility_criteria_raw" not in user_payload["trial"]
    assert user_payload["patient"]["patient_id"] == "SYNTH-PT-001"
    # Data minimization: location never leaves the service.
    assert not {"city", "zip_code", "latitude", "longitude"} & user_payload["patient"].keys()


async def test_missing_lvef_is_coerced_to_potentially_eligible() -> None:
    transport = ScriptedTransport(chat_completion_response(MISSING_LVEF_PAYLOAD))

    result = await fake_reasoner(transport).assess(TRIAL, PT_002)

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert result.missing_information_flags == [LVEF_FLAG]


async def test_unevidenced_violation_from_the_model_is_corrected_end_to_end() -> None:
    # The live false negative, replayed through the real SDK parse path.
    payload = assessment_payload(
        EligibilityStatus.INELIGIBLE,
        [
            clause_payload(ClauseStatus.VIOLATED, patient_evidence=NOT_DOCUMENTED_EVIDENCE),
            clause_payload(ClauseStatus.SATISFIED, "EXCLUSION", criterion_id="E1"),
        ],
    )
    transport = ScriptedTransport(chat_completion_response(payload))

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert result.clause_evaluations[0].status is ClauseStatus.UNKNOWN_NEEDS_LABS


# Wording is checked on whitespace-normalized text, so re-wrapping the prompt never fails a test.
_PROMPT_TEXT = " ".join(_SYSTEM_PROMPT.split())


def test_system_prompt_states_the_evidence_rule_with_the_exact_marker() -> None:
    assert f'write exactly "{NOT_DOCUMENTED_EVIDENCE}"' in _PROMPT_TEXT
    assert "YES and NO require cited chart evidence" in _PROMPT_TEXT


def test_system_prompt_separates_an_incompatible_record_from_a_missing_one() -> None:
    # An incompatible recorded fact is a NO; an absent test stays UNKNOWN (missing data never
    # decides anything). Both halves must be stated, or the first invites confident negatives.
    assert "records something incompatible with the criterion" in _PROMPT_TEXT
    assert "never recorded is still UNKNOWN, never NO" in _PROMPT_TEXT


def test_system_prompt_counts_a_negative_result_as_a_known_status() -> None:
    # "Known EGFR status" asks whether the test was done. Read as "has a known mutation", a
    # recorded negative becomes a false Ineligible (gpt-4o-mini) or a needless UNKNOWN (gpt-4o).
    assert "any recorded result meets it, negative included" in _PROMPT_TEXT


def test_system_prompt_keeps_the_trial_out_of_the_patients_evidence() -> None:
    # Live: in a "Trastuzumab Deruxtecan" trial, a chart listing plain trastuzumab was read as
    # prior antibody-drug-conjugate treatment; with a neutral title it was not.
    assert "Only the patient's chart is evidence about the patient" in _PROMPT_TEXT
    assert "not as a related drug" in _PROMPT_TEXT
    # The worked example, not the general rule, fixed the whole-trial case (E-11).
    assert (
        'for the exclusion "Prior treatment with an antibody-drug conjugate" and a chart reading '
        '"medications: trastuzumab", the answer is NO' in _PROMPT_TEXT
    )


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
    # The message must agree with the code: a transient outage is never reported as a rejection.
    assert ("rejected" in caught.value.message) == (expected_code == "OPENAI_REQUEST_REJECTED")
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
    assert payload["reasoning_clause_count"] == 4
    assert payload["reasoning_missing_flag_count"] == 1
    assert (payload["criteria_count"], payload["criteria_retried_count"]) == (4, 0)
    assert payload["criteria_unevaluated_count"] == 0
    assert payload["reasoning_latency_ms"] >= 0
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


# --- Criteria coverage (numbered items the model skipped) -------------------------------------

# A first pass that answers I1 and I2 but skips I3 (LVEF) and E1 (CNS metastases).
PARTIAL_FIRST_PASS = assessment_payload(
    EligibilityStatus.ELIGIBLE, [clause_payload(ClauseStatus.SATISFIED), ECOG_CLAUSE]
)
LVEF_SATISFIED = clause_payload(
    ClauseStatus.SATISFIED,
    criterion_id="I3",
    criterion_text=LVEF_CRITERION,
    patient_evidence="imaging: LVEF 62% on echocardiogram",
)


def _follow_up(*clauses: dict[str, Any]) -> httpx.Response:
    return chat_completion_response(
        assessment_payload(EligibilityStatus.ELIGIBLE, list(clauses), summary_rationale="Checked.")
    )


def _criteria_ids_sent(request: httpx.Request) -> list[str]:
    user_payload = json.loads(json.loads(request.content)["messages"][1]["content"])
    return [item["criterion_id"] for item in user_payload["trial"]["criteria"]]


async def test_trial_title_is_never_sent_to_the_model() -> None:
    # The title names the study drug, and the model read it into the patient's history.
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    await fake_reasoner(transport).assess(TRIAL, PT_001)

    (request,) = transport.requests
    user_payload = json.loads(json.loads(request.content)["messages"][1]["content"])
    assert "brief_title" not in user_payload["trial"]
    assert TRIAL.brief_title not in request.content.decode()


async def test_skipped_criteria_are_asked_again_and_merged() -> None:
    transport = ScriptedTransport(
        chat_completion_response(PARTIAL_FIRST_PASS), _follow_up(LVEF_SATISFIED, CNS_CLAUSE)
    )

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    first, follow_up = transport.requests
    assert _criteria_ids_sent(first) == ["I1", "I2", "I3", "E1"]
    assert _criteria_ids_sent(follow_up) == ["I3", "E1"]  # only what was skipped
    assert [c.criterion_id for c in result.clause_evaluations] == ["I1", "I2", "I3", "E1"]
    # The inclusion-only first pass was capped with "No exclusion criteria were evaluated";
    # once E1 is answered that cap and flag are stale and must not survive the merge.
    assert result.missing_information_flags == []
    assert result.overall_status is EligibilityStatus.ELIGIBLE
    assert "Follow-up on criteria skipped in the first pass (E1, I3)" in result.summary_rationale


async def test_a_none_exclusion_section_is_never_sent_and_caps_with_a_reason() -> None:
    # As NCT06603597 publishes it: the exclusion section is a single "* None" bullet.
    raw = CRITERIA.replace("* Active CNS metastases", "* None")
    trial = TRIAL.model_copy(
        update={"eligibility_criteria_raw": raw, "criteria": split_eligibility_criteria(raw)}
    )
    transport = ScriptedTransport(
        chat_completion_response(
            assessment_payload(
                EligibilityStatus.ELIGIBLE,
                [clause_payload(ClauseStatus.SATISFIED), ECOG_CLAUSE, LVEF_SATISFIED],
            )
        )
    )

    result = await fake_reasoner(transport).assess(trial, PT_001)

    (request,) = transport.requests  # nothing skipped, so no follow-up
    assert _criteria_ids_sent(request) == ["I1", "I2", "I3"]
    # Still never Eligible (US-2.3 coverage cap), but now the result says why.
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert result.missing_information_flags == [CLAUSE_COVERAGE_FLAGS[ClauseType.EXCLUSION]]


async def test_a_violation_found_by_the_follow_up_decides_the_verdict() -> None:
    # The live failure: the decisive requirement was skipped, so the first pass looked clean.
    violated = clause_payload(
        ClauseStatus.VIOLATED,
        criterion_id="I3",
        criterion_text=LVEF_CRITERION,
        patient_evidence="imaging: LVEF 38% on echocardiogram",
    )
    transport = ScriptedTransport(
        chat_completion_response(PARTIAL_FIRST_PASS), _follow_up(violated, CNS_CLAUSE)
    )

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert result.overall_status is EligibilityStatus.INELIGIBLE


async def test_criteria_still_skipped_after_the_follow_up_are_flagged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=REASONER_LOGGER)
    transport = ScriptedTransport(
        chat_completion_response(PARTIAL_FIRST_PASS), _follow_up(LVEF_SATISFIED)
    )

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert criteria_not_evaluated_flag(["E1"]) in result.missing_information_flags
    (record,) = [r for r in caplog.records if r.message == "clinical_reasoning.completed"]
    assert (record.criteria_retried_count, record.criteria_unevaluated_count) == (2, 1)  # type: ignore[attr-defined]


async def test_failed_follow_up_keeps_the_first_answer_and_flags_the_gap(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger=REASONER_LOGGER)
    transport = ScriptedTransport(
        chat_completion_response(PARTIAL_FIRST_PASS),
        openai_error_response(500, "server_error", UPSTREAM_SECRET),
    )

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert criteria_not_evaluated_flag(["I3", "E1"]) in result.missing_information_flags
    assert any(r.message == "clinical_reasoning.coverage_retry_failed" for r in caplog.records)


async def test_follow_up_answers_to_items_not_asked_are_ignored() -> None:
    # A re-judged I1 must not override (or duplicate) the first pass's answer.
    rejudged_i1 = clause_payload(ClauseStatus.VIOLATED, patient_evidence="conditions: metastatic")
    transport = ScriptedTransport(
        chat_completion_response(PARTIAL_FIRST_PASS),
        _follow_up(rejudged_i1, LVEF_SATISFIED, CNS_CLAUSE),
    )

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert [c.criterion_id for c in result.clause_evaluations] == ["I1", "I2", "I3", "E1"]
    assert result.overall_status is EligibilityStatus.ELIGIBLE


async def test_criterion_ids_are_matched_case_insensitively() -> None:
    lowercase = assessment_payload(
        EligibilityStatus.ELIGIBLE,
        [
            clause_payload(ClauseStatus.SATISFIED, criterion_id="i1"),
            ECOG_CLAUSE | {"criterion_id": " i2 "},
            LVEF_SATISFIED | {"criterion_id": "i3"},
            CNS_CLAUSE | {"criterion_id": "e1"},
        ],
    )
    transport = ScriptedTransport(chat_completion_response(lowercase))

    result = await fake_reasoner(transport).assess(TRIAL, PT_001)

    assert len(transport.requests) == 1
    assert result.overall_status is EligibilityStatus.ELIGIBLE


async def test_unnumbered_criteria_fall_back_to_free_text_and_are_flagged() -> None:
    free_text_trial = TRIAL.model_copy(update={"criteria": []})
    unnumbered = assessment_payload(
        EligibilityStatus.ELIGIBLE,
        [
            clause_payload(ClauseStatus.SATISFIED, criterion_id=None),
            CNS_CLAUSE | {"criterion_id": None},
        ],
    )
    transport = ScriptedTransport(chat_completion_response(unnumbered))

    result = await fake_reasoner(transport).assess(free_text_trial, PT_001)

    (request,) = transport.requests
    trial_payload = json.loads(json.loads(request.content)["messages"][1]["content"])["trial"]
    assert trial_payload["eligibility_criteria_raw"] == CRITERIA
    assert "criteria" not in trial_payload
    assert result.missing_information_flags == [CRITERIA_NOT_NUMBERED_FLAG]
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE


# --- The model answers a fact; code applies each criterion's direction (2026-12-07) ----------
#
# Replies below are written by hand in the model's wire format, never via the status-scripted
# fakes, so the direction rule is checked against literal answers and cannot cancel itself out.

EGFR_CRITERIA = (
    "Inclusion Criteria:\n* Non-small cell lung cancer\n* ECOG 0-1\n\n"
    "Exclusion Criteria:\n* EGFR activating mutations"
)
EGFR_TRIAL = TRIAL.model_copy(
    update={
        "nct_id": "NCT09990002",
        "eligibility_criteria_raw": EGFR_CRITERIA,
        "criteria": split_eligibility_criteria(EGFR_CRITERIA),
    }
)
EGFR_NEGATIVE = "biomarkers: EGFR NEGATIVE"


def _finding(
    criterion_id: str, clause_type: str, answer: str, evidence: str = HER2_EVIDENCE
) -> dict[str, Any]:
    return {
        "criterion_id": criterion_id,
        "clause_type": clause_type,
        "criterion_text": f"Criterion {criterion_id}",
        "patient_meets_condition": answer,
        "patient_evidence": evidence,
    }


def _wire_reply(*findings: dict[str, Any], overall: str = "ELIGIBLE") -> httpx.Response:
    return chat_completion_response(
        {
            "overall_status": overall,
            "model_reported_confidence": 0.9,
            "summary_rationale": "Synthetic rationale.",
            "clause_findings": list(findings),
            "missing_information_flags": [],
        }
    )


async def _assess_egfr(*findings: dict[str, Any], overall: str = "ELIGIBLE") -> Any:
    transport = ScriptedTransport(_wire_reply(*findings, overall=overall))
    return await fake_reasoner(transport).assess(EGFR_TRIAL, PT_001)


async def test_exclusion_the_patient_does_not_have_is_satisfied_not_violated() -> None:
    # The live false negative (NCT06568939): the chart records EGFR NEGATIVE, so the patient
    # does not have the excluded mutation and must not be ruled out by it.
    result = await _assess_egfr(
        _finding("I1", "INCLUSION", "YES", "conditions: NSCLC, adenocarcinoma"),
        _finding("I2", "INCLUSION", "YES", "ecog_performance_status: 1"),
        _finding("E1", "EXCLUSION", "NO", EGFR_NEGATIVE),
    )

    egfr = result.clause_evaluations[2]
    assert (egfr.status, egfr.patient_meets_condition) == (
        ClauseStatus.SATISFIED,
        ConditionAnswer.NO,
    )
    assert result.overall_status is EligibilityStatus.ELIGIBLE


async def test_exclusion_the_patient_has_is_violated() -> None:
    result = await _assess_egfr(
        _finding("I1", "INCLUSION", "YES", "conditions: NSCLC, adenocarcinoma"),
        _finding("I2", "INCLUSION", "YES", "ecog_performance_status: 1"),
        _finding("E1", "EXCLUSION", "YES", "biomarkers: EGFR exon 19 deletion"),
    )

    assert result.clause_evaluations[2].status is ClauseStatus.VIOLATED
    assert result.overall_status is EligibilityStatus.INELIGIBLE


async def test_inclusion_the_patient_does_not_meet_is_violated() -> None:
    result = await _assess_egfr(
        _finding("I1", "INCLUSION", "YES", "conditions: NSCLC, adenocarcinoma"),
        _finding("I2", "INCLUSION", "NO", "ecog_performance_status: 3"),
        _finding("E1", "EXCLUSION", "NO", EGFR_NEGATIVE),
    )

    assert [c.status for c in result.clause_evaluations] == [
        ClauseStatus.SATISFIED,
        ClauseStatus.VIOLATED,
        ClauseStatus.SATISFIED,
    ]
    assert result.overall_status is EligibilityStatus.INELIGIBLE


async def test_unknown_answer_needs_labs_for_either_clause_type() -> None:
    result = await _assess_egfr(
        _finding("I1", "INCLUSION", "YES", "conditions: NSCLC, adenocarcinoma"),
        _finding("I2", "INCLUSION", "UNKNOWN", NOT_DOCUMENTED_EVIDENCE),
        _finding("E1", "EXCLUSION", "UNKNOWN", NOT_DOCUMENTED_EVIDENCE),
    )

    assert [c.status for c in result.clause_evaluations[1:]] == [
        ClauseStatus.UNKNOWN_NEEDS_LABS,
        ClauseStatus.UNKNOWN_NEEDS_LABS,
    ]
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE


async def test_unevidenced_yes_or_no_stays_unknown() -> None:
    # Absence of a record decides nothing, whichever way the model answered.
    result = await _assess_egfr(
        _finding("I1", "INCLUSION", "YES", "conditions: NSCLC, adenocarcinoma"),
        _finding("I2", "INCLUSION", "NO", NOT_DOCUMENTED_EVIDENCE),
        _finding("E1", "EXCLUSION", "YES", NOT_DOCUMENTED_EVIDENCE),
    )

    assert [c.status for c in result.clause_evaluations[1:]] == [
        ClauseStatus.UNKNOWN_NEEDS_LABS,
        ClauseStatus.UNKNOWN_NEEDS_LABS,
    ]
    # The reviewer still sees what the model actually claimed.
    assert [c.patient_meets_condition for c in result.clause_evaluations[1:]] == [
        ConditionAnswer.NO,
        ConditionAnswer.YES,
    ]
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE


async def test_clause_type_comes_from_the_numbered_criterion_not_the_model() -> None:
    # The model labels the EGFR exclusion (E1) as an inclusion; our numbering wins, so its "NO"
    # (no mutation) satisfies the exclusion instead of violating a phantom inclusion.
    result = await _assess_egfr(
        _finding("I1", "INCLUSION", "YES", "conditions: NSCLC, adenocarcinoma"),
        _finding("I2", "INCLUSION", "YES", "ecog_performance_status: 1"),
        _finding("e1", "INCLUSION", "NO", EGFR_NEGATIVE),
    )

    egfr = result.clause_evaluations[2]
    assert (egfr.clause_type, egfr.status) == (ClauseType.EXCLUSION, ClauseStatus.SATISFIED)
    assert result.overall_status is EligibilityStatus.ELIGIBLE


async def test_free_text_criteria_keep_the_models_clause_type() -> None:
    unnumbered = TRIAL.model_copy(update={"criteria": []})
    transport = ScriptedTransport(
        _wire_reply(
            {**_finding("I1", "INCLUSION", "YES"), "criterion_id": None},
            {**_finding("E1", "EXCLUSION", "NO", EGFR_NEGATIVE), "criterion_id": None},
        )
    )

    result = await fake_reasoner(transport).assess(unnumbered, PT_001)

    assert [(c.clause_type, c.status) for c in result.clause_evaluations] == [
        (ClauseType.INCLUSION, ClauseStatus.SATISFIED),
        (ClauseType.EXCLUSION, ClauseStatus.SATISFIED),
    ]
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE  # unnumbered: capped


async def test_model_is_asked_for_a_fact_never_a_status() -> None:
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    await fake_reasoner(transport).assess(TRIAL, PT_001)

    schema = json.loads(transport.requests[0].content)["response_format"]["json_schema"]
    finding = schema["schema"]["$defs"]["ClauseFinding"]["properties"]
    assert "patient_meets_condition" in finding
    assert "status" not in finding
    assert "clause_evaluations" not in schema["schema"]["properties"]
