"""Deterministic protocol eligibility pre-filter (US-2.2).

`evaluate_prefilter` is pure: it reads attributes of an already-loaded `Study` and
`SyntheticPatient`, performs no I/O, and holds no state. It is the single implementation of the
hard demographic/status rules, shared by single-pair matching, cohort screening, and
`force_llm` overrides, so obvious mismatches are excluded in microseconds before any LLM call.

Every applicable reason is collected (never short-circuited) in a fixed order (status, age,
sex) so clinicians and the audit ledger see all hard exclusions at once, reproducibly.
"""

from app.models.study import Study
from app.models.synthetic_patient import SyntheticPatient
from app.schemas.eligibility import PreFilterExclusionReason, PreFilterResult
from app.schemas.ingestion import DEFAULT_SEX

RECRUITING_STATUS = "RECRUITING"
_SEX_ALIASES = {"M": "MALE", "F": "FEMALE"}


def _normalize_sex(value: str | None) -> str | None:
    """Uppercase, map `M`/`F` to `MALE`/`FEMALE`; blank or missing means unknown (`None`)."""
    candidate = (value or "").strip().upper()
    return _SEX_ALIASES.get(candidate, candidate) or None


def _exclusion_reasons(study: Study, patient: SyntheticPatient) -> list[PreFilterExclusionReason]:
    reasons: list[PreFilterExclusionReason] = []

    if (study.overall_status or "").strip().upper() != RECRUITING_STATUS:
        reasons.append(PreFilterExclusionReason.STUDY_NOT_RECRUITING)

    # Bounds are inclusive, matching ClinicalTrials.gov semantics: "18 Years" minimum admits 18.
    min_age, max_age, age = study.min_age_years, study.max_age_years, patient.age_years
    if min_age is not None or max_age is not None:
        if age is None:
            reasons.append(PreFilterExclusionReason.MISSING_DEMOGRAPHICS)
        else:
            if min_age is not None and age < min_age:
                reasons.append(PreFilterExclusionReason.AGE_BELOW_MINIMUM)
            if max_age is not None and age > max_age:
                reasons.append(PreFilterExclusionReason.AGE_ABOVE_MAXIMUM)

    study_sex = _normalize_sex(study.sex)
    if study_sex is not None and study_sex != DEFAULT_SEX:
        patient_sex = _normalize_sex(patient.sex)
        if patient_sex is None:
            # One code per missing-data condition: age and sex both absent is reported once.
            if PreFilterExclusionReason.MISSING_DEMOGRAPHICS not in reasons:
                reasons.append(PreFilterExclusionReason.MISSING_DEMOGRAPHICS)
        elif patient_sex != study_sex:
            reasons.append(PreFilterExclusionReason.SEX_MISMATCH)

    return reasons


def evaluate_prefilter(study: Study, patient: SyntheticPatient) -> PreFilterResult:
    """Apply the hard status/age/sex rules; `passed` is True only when no rule excludes."""
    reasons = _exclusion_reasons(study, patient)
    return PreFilterResult(
        passed=not reasons,
        exclusion_reasons=reasons,
        patient_id=patient.patient_id,
        nct_id=study.nct_id,
    )
