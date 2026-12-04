"""Opt-in live OpenAI check (US-2.3/2.4): `pytest -m live`, with OPENAI_API_KEY set.

The offline evals prove the client's behaviour against a faked transport; only a real call proves
that OpenAI's Structured Outputs strict mode accepts the `TrialClinicalAssessment` JSON schema
(`minLength`, `minimum`, `maximum`, enums). A rejected schema surfaces as an HTTP 400, i.e.
`OPENAI_REQUEST_REJECTED`. Uses synthetic data only; never part of the default run.
"""

import pytest
from openai import AsyncOpenAI

from app.clients import LLMClinicalReasoner
from app.core.config import get_settings
from app.schemas import (
    EligibilityStatus,
    PatientClinicalContext,
    TrialClinicalAssessment,
    TrialCriteriaContext,
)
from app.services.eligibility_criteria import split_eligibility_criteria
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
        result = await LLMClinicalReasoner(client).assess(TRIAL, PATIENT)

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
