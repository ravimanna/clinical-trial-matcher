"""Opt-in live OpenAI check (US-2.3/2.4): `pytest -m live`, with OPENAI_API_KEY set.

The offline evals prove the client's behaviour against a faked transport; only a real call proves
that OpenAI's Structured Outputs strict mode accepts the `ClinicalAssessmentResponse` JSON schema
(`minLength`, `minimum`, `maximum`, enums), and that a real model no longer reverses exclusions.
A rejected schema surfaces as an HTTP 400, i.e. `OPENAI_REQUEST_REJECTED`. Uses synthetic data
only; never part of the default run.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from openai import AsyncOpenAI

from app.clients import LLMClinicalReasoner
from app.clients.redacting_openai_client import RedactingOpenAIClient
from app.core.config import get_settings
from app.domain.eligibility_criteria import split_eligibility_criteria
from app.schemas import (
    ClauseStatus,
    ConditionAnswer,
    EligibilityStatus,
    PatientClinicalContext,
    StudyEvaluationRecord,
    TrialClinicalAssessment,
    TrialCriteriaContext,
)
from evals.helpers import SYNTHETIC_CRITERIA

pytestmark = pytest.mark.live

TRIAL = TrialCriteriaContext(
    nct_id="NCT09990001",
    brief_title="Synthetic Study of Drug X in HER2+ Breast Cancer",
    conditions=["HER2-positive Breast Cancer"],
    eligibility_criteria_raw=SYNTHETIC_CRITERIA,
    criteria=split_eligibility_criteria(SYNTHETIC_CRITERIA),
    min_age_years=18,
    max_age_years=75,
    sex="FEMALE",
)
# Deliberately has no LVEF / echocardiogram on file.
PATIENT = PatientClinicalContext.model_validate(
    {
        "patient_id": "SYNTH-PT-002",
        "age_years": 47,
        "sex": "FEMALE",
        "conditions": [{"display": "Malignant neoplasm of breast, HER2-positive, metastatic"}],
        "biomarkers": [{"name": "HER2", "result": "POSITIVE", "value": 3, "unit": "IHC score"}],
        "lab_results": [{"name": "Hemoglobin", "loinc_code": "718-7", "value": 12.2}],
        "medications": ["trastuzumab"],
        "ecog_performance_status": 1,
    }
)


async def test_openai_strict_mode_accepts_the_assessment_schema() -> None:
    settings = get_settings()
    api_key = settings.OPENAI_API_KEY.get_secret_value()
    if not api_key:
        pytest.skip("OPENAI_API_KEY is not set")

    async with AsyncOpenAI(
        api_key=api_key, timeout=settings.OPENAI_TIMEOUT_SECONDS, max_retries=1
    ) as client:
        result = await LLMClinicalReasoner(RedactingOpenAIClient(client)).assess(TRIAL, PATIENT)

    assert isinstance(result, TrialClinicalAssessment)
    assert result.clause_evaluations, "the model returned no clause evaluations"
    # Strict mode accepted the criterion_id field, and every numbered item got an answer (after
    # at most one follow-up), otherwise a "Criteria not evaluated" flag names the gap.
    answered = {c.criterion_id for c in result.clause_evaluations}
    unevaluated = {"I1", "I2", "I3", "E1"} - answered
    assert not unevaluated or any(
        flag.startswith("Criteria not evaluated") for flag in result.missing_information_flags
    )
    # The chart has no LVEF, so the guardrail must never let this pair come back ELIGIBLE.
    assert result.overall_status is not EligibilityStatus.ELIGIBLE


# The live false negative of 2026-12-07 (NCT06568939, SYNTH-PT-003): an EGFR-negative patient was
# ruled out by the exclusion "EGFR activating mutations". Synthetic trial and chart.
EGFR_CRITERIA = (
    "Inclusion Criteria:\n"
    "* Must have histologically documented NSCLC that is locally advanced or metastatic.\n"
    "* Must have an ECOG Performance Status of 0 to 1.\n\n"
    "Exclusion Criteria:\n"
    "* EGFR activating mutations (e.g., EGFR Exon 19 deletions, T790M, Exon 21 L858R).\n"
    "* Received prior docetaxel therapy."
)
EGFR_TRIAL = TrialCriteriaContext(
    nct_id="NCT09990003",
    brief_title="Synthetic Study of Drug Y in Previously Treated Non-Squamous NSCLC",
    conditions=["Non-Small Cell Lung Cancer"],
    eligibility_criteria_raw=EGFR_CRITERIA,
    criteria=split_eligibility_criteria(EGFR_CRITERIA),
    min_age_years=18,
    sex="ALL",
)
EGFR_NEGATIVE_PATIENT = PatientClinicalContext.model_validate(
    {
        "patient_id": "SYNTH-PT-003",
        "age_years": 63,
        "sex": "MALE",
        "conditions": [{"display": "Non-small cell lung cancer, adenocarcinoma, stage IV"}],
        "biomarkers": [{"name": "EGFR", "result": "NEGATIVE"}],
        "medications": ["carboplatin", "pemetrexed"],
        "ecog_performance_status": 1,
    }
)


async def test_an_egfr_negative_patient_is_never_excluded_for_egfr_mutations() -> None:
    settings = get_settings()
    api_key = settings.OPENAI_API_KEY.get_secret_value()
    if not api_key:
        pytest.skip("OPENAI_API_KEY is not set")

    async with AsyncOpenAI(
        api_key=api_key, timeout=settings.OPENAI_TIMEOUT_SECONDS, max_retries=1
    ) as client:
        result = await LLMClinicalReasoner(RedactingOpenAIClient(client)).assess(
            EGFR_TRIAL, EGFR_NEGATIVE_PATIENT
        )

    egfr = [c for c in result.clause_evaluations if c.criterion_id == "E1"]
    assert egfr, "the EGFR exclusion was not answered"
    assert all(c.status is not ClauseStatus.VIOLATED for c in egfr), egfr
    assert result.overall_status is not EligibilityStatus.INELIGIBLE, result.clause_evaluations


# --- Known-hard cases: the seed of the clinical accuracy evals (US-5.3a) ------------------------
#
# Each case is one criterion a real model has got wrong (or the guard against over-correcting
# one), on a synthetic chart, with the answers a correct model may give. Cases still failing are
# marked xfail with their reason, so the set records known errors and shows when one is fixed.
# Answers are checked, not verdicts: a case pins down exactly one judgement. A case asks its one
# criterion alone, so a misreading that appears only among a trial's full criteria list passes
# here; the US-5.3a evals must also run whole trials.

_YES, _NO, _UNKNOWN = ConditionAnswer.YES, ConditionAnswer.NO, ConditionAnswer.UNKNOWN
_KNOWN_FAILURE = "Known misreading by the configured model (US-2.3 Decisions); not yet fixed"


@dataclass(frozen=True)
class KnownHardCase:
    case_id: str
    source: str
    section: str  # "Inclusion" or "Exclusion"
    criterion: str
    chart: dict[str, Any]
    allowed: frozenset[ConditionAnswer]
    known_failure: bool = False


_NSCLC_CHART = {
    "age_years": 63,
    "sex": "MALE",
    "conditions": [{"display": "Non-small cell lung cancer, adenocarcinoma, stage IV"}],
    "ecog_performance_status": 1,
}

KNOWN_HARD_CASES = [
    KnownHardCase(
        "egfr-negative-vs-egfr-exclusion",
        "NCT06568939, SYNTH-PT-003/014: exclusion read backwards (fixed by D-14)",
        "Exclusion",
        "EGFR activating mutations (e.g., EGFR Exon 19 deletions, T790M, Exon 21 L858R).",
        _NSCLC_CHART | {"biomarkers": [{"name": "EGFR", "result": "NEGATIVE"}]},
        frozenset({_NO}),
    ),
    KnownHardCase(
        "colon-primary-vs-required-nsclc",
        "NCT06568939, SYNTH-PT-005: answered UNKNOWN, so a colon patient was shortlisted",
        "Inclusion",
        "Must have histologically or cytologically documented NSCLC that is locally advanced "
        "or metastatic.",
        {
            "age_years": 75,
            "sex": "MALE",
            "conditions": [{"display": "Malignant neoplasm of colon, metastatic"}],
            "biomarkers": [{"name": "KRAS", "result": "WILD_TYPE"}],
        },
        frozenset({_NO}),
    ),
    KnownHardCase(
        "untested-egfr-stays-unknown",
        "Guard for the prompt rule above: an absent test must not become a confident NO",
        "Inclusion",
        "Must have a documented EGFR activating mutation.",
        _NSCLC_CHART,
        frozenset({_UNKNOWN}),
    ),
    KnownHardCase(
        "egfr-negative-is-a-known-status",
        "NCT06568939, SYNTH-PT-010/012/013: a recorded negative read as no known status "
        "(gpt-4o-mini, 4 of 4 runs even with the prompt rule; gpt-4o correct)",
        "Inclusion",
        "Must have a known epidermal growth factor receptor (EGFR) activating mutation status.",
        _NSCLC_CHART | {"biomarkers": [{"name": "EGFR", "result": "NEGATIVE"}]},
        frozenset({_YES}),
    ),
    KnownHardCase(
        "trastuzumab-is-not-an-adc",
        "NCT05950945, SYNTH-PT-001/002: trastuzumab taken for an antibody-drug conjugate "
        "(in the full trial only, and still on gpt-4o there for 1 of 2 patients; correct when "
        "asked alone, 4 of 4 runs)",
        "Exclusion",
        "Prior treatment with an antibody drug conjugate (ADC).",
        {
            "age_years": 54,
            "sex": "FEMALE",
            "conditions": [{"display": "Malignant neoplasm of breast, HER2-positive"}],
            "medications": ["trastuzumab"],
        },
        frozenset({_NO, _UNKNOWN}),
    ),
    KnownHardCase(
        "haemoglobin-is-not-a-prognosis",
        "NCT06568939, SYNTH-PT-013: life expectancy judged from a haemoglobin value "
        "(in the full trial only; correct when asked alone, 4 of 4 runs)",
        "Inclusion",
        "Projected life expectancy of at least 12 weeks.",
        _NSCLC_CHART | {"lab_results": [{"name": "Hemoglobin", "value": 11.8, "unit": "g/dL"}]},
        frozenset({_UNKNOWN, _YES}),
    ),
    KnownHardCase(
        "one-regimen-is-one-line",
        "NCT06568939, SYNTH-PT-013: one platinum doublet read as more than one line "
        "(gpt-4o-mini: 3 of 4 runs correct when asked alone; gpt-4o correct)",
        "Inclusion",
        "Must have received no more than 1 line of prior systemic cytotoxic chemotherapy in the "
        "locally advanced or metastatic setting.",
        _NSCLC_CHART | {"medications": ["carboplatin", "paclitaxel", "pembrolizumab"]},
        frozenset({_YES, _UNKNOWN}),
    ),
]


def _case_params() -> list[Any]:
    return [
        pytest.param(
            case,
            id=case.case_id,
            marks=[pytest.mark.xfail(reason=_KNOWN_FAILURE, strict=False)]
            if case.known_failure
            else [],
        )
        for case in KNOWN_HARD_CASES
    ]


async def _assess(
    trial: TrialCriteriaContext, patient: PatientClinicalContext
) -> TrialClinicalAssessment:
    settings = get_settings()
    api_key = settings.OPENAI_API_KEY.get_secret_value()
    if not api_key:
        pytest.skip("OPENAI_API_KEY is not set")
    async with AsyncOpenAI(
        api_key=api_key, timeout=settings.OPENAI_TIMEOUT_SECONDS, max_retries=1
    ) as client:
        return await LLMClinicalReasoner(RedactingOpenAIClient(client)).assess(trial, patient)


def _assert_answer(
    result: TrialClinicalAssessment, target: str, allowed: frozenset[ConditionAnswer], source: str
) -> None:
    answers = [c for c in result.clause_evaluations if c.criterion_id == target]
    assert answers, f"{target} was not answered"
    for clause in answers:
        assert clause.patient_meets_condition in allowed, (
            f"{source}: answered {clause.patient_meets_condition} "
            f"({clause.patient_evidence!r}), expected one of {sorted(allowed)}"
        )


@pytest.mark.parametrize("case", _case_params())
async def test_known_hard_case(case: KnownHardCase) -> None:
    criteria = f"{case.section} Criteria:\n* {case.criterion}"
    trial = TrialCriteriaContext(
        nct_id="NCT09990004",
        brief_title="Synthetic Known-Hard Case",
        conditions=[],
        eligibility_criteria_raw=criteria,
        criteria=split_eligibility_criteria(criteria),
        min_age_years=18,
        sex="ALL",
    )
    patient = PatientClinicalContext.model_validate({"patient_id": "SYNTH-PT-990"} | case.chart)

    result = await _assess(trial, patient)

    _assert_answer(result, trial.criteria[0].criterion_id, case.allowed, case.source)


# --- Whole-trial known-hard cases ---------------------------------------------------------------
#
# Misreadings that appear only when the model sees a trial's full criteria list (and title): the
# public registry record as ingested, a synthetic chart, and the one answer checked. Stored as
# fixtures in evals/data/whole_trial_*.json, so a case replays exactly what the model saw live.

_WHOLE_TRIAL_FIXTURES = sorted((Path(__file__).parent / "data").glob("whole_trial_*.json"))


@dataclass(frozen=True)
class WholeTrialCase:
    case_id: str
    source: str
    trial: TrialCriteriaContext
    patient: PatientClinicalContext
    target_criterion_id: str
    allowed: frozenset[ConditionAnswer]
    known_failure: bool


def _whole_trial(study: dict[str, Any]) -> TrialCriteriaContext:
    # Built as MatchEvaluationService.decide() builds it, so the model sees what screening sends.
    record = StudyEvaluationRecord.model_validate(study)
    return TrialCriteriaContext.model_validate(record.model_dump()).model_copy(
        update={"criteria": split_eligibility_criteria(record.eligibility_criteria_raw)}
    )


def _target_criterion_id(trial: TrialCriteriaContext, contains: str) -> str:
    # Located by text, not by ID, so a splitter change cannot silently retarget the case.
    (match,) = [c for c in trial.criteria if contains.lower() in c.text.lower()]
    return match.criterion_id


def _load_whole_trial_cases() -> list[WholeTrialCase]:
    cases: list[WholeTrialCase] = []
    for path in _WHOLE_TRIAL_FIXTURES:
        fixture = json.loads(path.read_text())
        trial = _whole_trial(fixture["study"])
        patients = {p["patient_id"]: p for p in fixture["patients"]}
        cases += [
            WholeTrialCase(
                case_id=case["case_id"],
                source=case["source"],
                trial=trial,
                patient=PatientClinicalContext.model_validate(patients[case["patient_id"]]),
                target_criterion_id=_target_criterion_id(trial, case["criterion_contains"]),
                allowed=frozenset(ConditionAnswer(a) for a in case["allowed"]),
                known_failure=case["known_failure"],
            )
            for case in fixture["cases"]
        ]
    return cases


def _whole_trial_params() -> list[Any]:
    return [
        pytest.param(
            case,
            id=case.case_id,
            marks=[pytest.mark.xfail(reason=_KNOWN_FAILURE, strict=False)]
            if case.known_failure
            else [],
        )
        for case in _load_whole_trial_cases()
    ]


@pytest.mark.parametrize("case", _whole_trial_params())
async def test_whole_trial_known_hard_case(case: WholeTrialCase) -> None:
    result = await _assess(case.trial, case.patient)

    _assert_answer(result, case.target_criterion_id, case.allowed, case.source)
