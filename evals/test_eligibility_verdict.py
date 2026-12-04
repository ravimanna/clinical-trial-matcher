"""Verdict rules applied on top of the pre-filter and the LLM (US-2.4). Pure: no database."""

from app.domain.eligibility_verdict import finalize_llm_assessment, hold_prefilter_exclusion
from app.schemas.eligibility import (
    EligibilityStatus,
    MissingDemographic,
    PreFilterExclusionReason,
    PreFilterResult,
    TrialClinicalAssessment,
)
from evals.openai_fakes import ELIGIBLE_PAYLOAD


def _llm_eligible() -> TrialClinicalAssessment:
    return TrialClinicalAssessment.model_validate(ELIGIBLE_PAYLOAD)


def test_passed_prefilter_leaves_the_llm_verdict_untouched() -> None:
    prefilter = PreFilterResult(passed=True, patient_id="SYNTH-PT-001", nct_id="NCT09990001")

    assert hold_prefilter_exclusion(_llm_eligible(), prefilter) == _llm_eligible()


def test_failed_prefilter_holds_ineligible_and_keeps_clause_analysis() -> None:
    prefilter = PreFilterResult(
        passed=False,
        exclusion_reasons=[PreFilterExclusionReason.SEX_MISMATCH],
        patient_id="SYNTH-PT-006",
        nct_id="NCT09990001",
    )

    held = hold_prefilter_exclusion(_llm_eligible(), prefilter)

    assert held.overall_status is EligibilityStatus.INELIGIBLE
    assert held.clause_evaluations == _llm_eligible().clause_evaluations
    assert "SEX_MISMATCH" in held.summary_rationale


def test_finalize_caps_missing_data_before_holding_the_exclusion() -> None:
    # Flagging re-validates, which lifts an INELIGIBLE that has no violated clause; with the
    # hold applied first, this excluded patient would come out POTENTIALLY_ELIGIBLE.
    prefilter = PreFilterResult(
        passed=False,
        exclusion_reasons=[PreFilterExclusionReason.SEX_MISMATCH],
        missing_demographics=[MissingDemographic.AGE],
        patient_id="SYNTH-PT-902",
        nct_id="NCT09990001",
    )

    final = finalize_llm_assessment(_llm_eligible(), prefilter)

    assert final.overall_status is EligibilityStatus.INELIGIBLE
    assert MissingDemographic.AGE.flag in final.missing_information_flags
