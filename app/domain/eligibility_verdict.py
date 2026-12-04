"""How the stored verdict is decided from the pre-filter and, when it ran, the LLM (US-2.4).

Pure functions: no I/O, so every caller (single pair, cohort screening, sign-off) reaches the same
verdict for the same inputs.
"""

from app.schemas.eligibility import (
    CRITERIA_UNAVAILABLE_FLAG,
    EligibilityStatus,
    PreFilterResult,
    TrialClinicalAssessment,
)

PREFILTER_ONLY_REASON = "Eligibility evaluation: deterministic pre-filter exclusion"
MISSING_DEMOGRAPHICS_REASON = "Eligibility evaluation: restricted demographics not recorded"
CRITERIA_UNAVAILABLE_REASON = "Eligibility evaluation: trial has no eligibility criteria text"
LLM_REASON = "Eligibility evaluation: LLM clause reasoning"
FORCED_LLM_REASON = "Eligibility evaluation: LLM clause reasoning forced past pre-filter"


def _reasons_text(prefilter: PreFilterResult) -> str:
    return ", ".join(reason.value for reason in prefilter.exclusion_reasons)


def _missing_demographic_flags(prefilter: PreFilterResult) -> list[str]:
    return [missing.flag for missing in prefilter.missing_demographics]


def deterministic_assessment(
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


def finalize_llm_assessment(
    assessment: TrialClinicalAssessment, prefilter: PreFilterResult
) -> TrialClinicalAssessment:
    """Apply the hard-rule outcome to an LLM verdict.

    Order matters: flagging re-validates, which may lift an INELIGIBLE that has no violated
    clause, so the hard-rule hold must come last.
    """
    return hold_prefilter_exclusion(flag_missing_demographics(assessment, prefilter), prefilter)
