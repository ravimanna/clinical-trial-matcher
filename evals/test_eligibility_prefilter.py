"""Deterministic eligibility pre-filter (US-2.2). Pure unit tests: no database.

`Study` and `SyntheticPatient` are transient ORM instances (never added to a session). Patients
come from the pinned reference fixture so the documented edge cases are exercised directly.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from app.core.database import Base
from app.domain.eligibility_prefilter import evaluate_prefilter
from app.schemas import (
    MissingDemographic,
    PatientClinicalContext,
    PreFilterExclusionReason,
    PreFilterResult,
    StudyEvaluationRecord,
)
from evals.helpers import load_core_scenarios

Reason = PreFilterExclusionReason
Missing = MissingDemographic
NCT_ID = "NCT09990001"


def _study(**overrides: Any) -> StudyEvaluationRecord:
    fields: dict[str, Any] = {
        "nct_id": NCT_ID,
        "brief_title": "Synthetic Study of Drug X",
        "overall_status": "RECRUITING",
        "sex": "ALL",
        "min_age_years": None,
        "max_age_years": None,
    }
    return StudyEvaluationRecord(**(fields | overrides))


def _core_patient(patient_id: str, **overrides: Any) -> PatientClinicalContext:
    [item] = [p for p in load_core_scenarios().patients if p.patient_id == patient_id]
    return PatientClinicalContext.model_validate(item.model_dump(mode="json") | overrides)


def _patient(**fields: Any) -> PatientClinicalContext:
    return PatientClinicalContext(
        **({"patient_id": "SYNTH-PT-900", "age_years": 50, "sex": "FEMALE"} | fields)
    )


def _reasons(study: StudyEvaluationRecord, patient: PatientClinicalContext) -> list[Reason]:
    return evaluate_prefilter(study, patient).exclusion_reasons


# --- passing cases ----------------------------------------------------------------------------


def test_recruiting_all_comers_study_passes() -> None:
    result = evaluate_prefilter(_study(), _core_patient("SYNTH-PT-001"))

    assert result == PreFilterResult(
        passed=True, exclusion_reasons=[], patient_id="SYNTH-PT-001", nct_id=NCT_ID
    )


def test_minimum_age_is_inclusive() -> None:
    patient = _core_patient("SYNTH-PT-004")
    assert patient.age_years == 18

    assert evaluate_prefilter(_study(min_age_years=18), patient).passed


def test_maximum_age_is_inclusive() -> None:
    patient = _core_patient("SYNTH-PT-005")
    assert patient.age_years == 75

    assert evaluate_prefilter(_study(max_age_years=75), patient).passed


@pytest.mark.parametrize(
    ("patient_id", "sex"), [("SYNTH-PT-006", "MALE"), ("SYNTH-PT-007", "FEMALE")]
)
def test_matching_sex_restricted_study_passes(patient_id: str, sex: str) -> None:
    assert evaluate_prefilter(_study(sex=sex), _core_patient(patient_id)).passed


def test_missing_age_is_irrelevant_without_age_bounds() -> None:
    assert evaluate_prefilter(_study(), _patient(age_years=None)).passed


def test_missing_sex_is_irrelevant_for_all_comers_study() -> None:
    assert evaluate_prefilter(_study(sex="ALL"), _patient(sex=None)).passed


@pytest.mark.parametrize("status", ["recruiting", "  RECRUITING ", "Recruiting"])
def test_recruiting_status_is_normalized(status: str) -> None:
    assert evaluate_prefilter(_study(overall_status=status), _patient()).passed


@pytest.mark.parametrize(
    ("study_sex", "patient_sex"),
    [("F", "FEMALE"), ("FEMALE", "f"), (" m ", "MALE"), ("male", "M")],
)
def test_sex_aliases_are_normalized_on_both_sides(study_sex: str, patient_sex: str) -> None:
    assert evaluate_prefilter(_study(sex=study_sex), _patient(sex=patient_sex)).passed


# Blank is the stored form of "unset": the column (and `StudyEvaluationRecord.sex`) is not null.
@pytest.mark.parametrize("study_sex", ["", "all"])
def test_unset_or_all_study_sex_imposes_no_restriction(study_sex: str) -> None:
    assert evaluate_prefilter(_study(sex=study_sex), _patient(sex="MALE")).passed


# --- single exclusions ------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["COMPLETED", "TERMINATED", "NOT_YET_RECRUITING", ""])
def test_non_recruiting_study_is_excluded(status: str) -> None:
    assert _reasons(_study(overall_status=status), _patient()) == [Reason.STUDY_NOT_RECRUITING]


def test_age_below_minimum_is_excluded() -> None:
    assert _reasons(_study(min_age_years=18), _patient(age_years=17)) == [Reason.AGE_BELOW_MINIMUM]


def test_age_above_maximum_is_excluded() -> None:
    assert _reasons(_study(max_age_years=75), _patient(age_years=76)) == [Reason.AGE_ABOVE_MAXIMUM]


def test_sex_mismatch_is_excluded() -> None:
    patient = _core_patient("SYNTH-PT-006")  # male, prostate cancer

    assert _reasons(_study(sex="FEMALE"), patient) == [Reason.SEX_MISMATCH]


# --- missing demographics: a data gap, never an exclusion ------------------------------------


@pytest.mark.parametrize("bounds", [{"min_age_years": 18}, {"max_age_years": 75}])
def test_missing_age_with_any_age_bound_is_reported_missing_not_excluded(
    bounds: dict[str, int],
) -> None:
    result = evaluate_prefilter(_study(**bounds), _patient(age_years=None))

    assert (result.passed, result.excluded) == (False, False)
    assert result.missing_demographics == [Missing.AGE]


@pytest.mark.parametrize("patient_sex", [None, "", "  "])
def test_missing_sex_in_sex_restricted_study_is_reported_missing_not_excluded(
    patient_sex: str | None,
) -> None:
    result = evaluate_prefilter(_study(sex="MALE"), _patient(sex=patient_sex))

    assert (result.passed, result.excluded) == (False, False)
    assert result.missing_demographics == [Missing.SEX]


def test_missing_demographic_flags_name_the_field_to_record() -> None:
    assert [m.flag for m in Missing] == ["Age not recorded in chart", "Sex not recorded in chart"]


# --- compound failures ------------------------------------------------------------------------


def test_every_applicable_reason_is_reported_in_fixed_order() -> None:
    study = _study(overall_status="TERMINATED", max_age_years=60, sex="FEMALE")
    patient = _core_patient("SYNTH-PT-006")  # 68, male

    assert _reasons(study, patient) == [
        Reason.STUDY_NOT_RECRUITING,
        Reason.AGE_ABOVE_MAXIMUM,
        Reason.SEX_MISMATCH,
    ]


def test_status_and_age_failures_are_reported_together() -> None:
    study = _study(overall_status="COMPLETED", min_age_years=65, sex="FEMALE")
    patient = _core_patient("SYNTH-PT-004")  # 18, female: sex matches

    assert _reasons(study, patient) == [Reason.STUDY_NOT_RECRUITING, Reason.AGE_BELOW_MINIMUM]


def test_exclusions_and_missing_demographics_are_reported_separately() -> None:
    study = _study(overall_status="COMPLETED", min_age_years=18, sex="MALE")

    result = evaluate_prefilter(study, _patient(age_years=None, sex=None))

    assert result.excluded
    assert result.exclusion_reasons == [Reason.STUDY_NOT_RECRUITING]
    assert result.missing_demographics == [Missing.AGE, Missing.SEX]


def test_result_identifies_the_pair_and_touches_no_database() -> None:
    study, patient = _study(overall_status="COMPLETED"), _core_patient("SYNTH-PT-003")

    result = evaluate_prefilter(study, patient)

    assert (result.passed, result.patient_id, result.nct_id) == (False, "SYNTH-PT-003", NCT_ID)
    # Pure: the inputs are plain records with no session to query through, and the domain
    # layer may not import the ORM or the database (guardrail 5).
    assert not isinstance(study, Base) and not isinstance(patient, Base)


# --- PreFilterResult invariants ---------------------------------------------------------------


def _result(**fields: Any) -> PreFilterResult:
    return PreFilterResult.model_validate({"patient_id": "SYNTH-PT-001", "nct_id": NCT_ID} | fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"passed": True, "exclusion_reasons": ["SEX_MISMATCH"]},
        {"passed": False, "exclusion_reasons": []},
        {"passed": False},
        {"passed": False, "exclusion_reasons": ["SEX_MISMATCH", "SEX_MISMATCH"]},
        {"passed": False, "exclusion_reasons": ["NOT_A_REASON"]},
        {"passed": False, "exclusion_reasons": ["MISSING_DEMOGRAPHICS"]},
        {"passed": True, "missing_demographics": ["AGE"]},
        {"passed": False, "missing_demographics": ["AGE", "AGE"]},
    ],
    ids=[
        "pass-with-reasons",
        "fail-without-reasons",
        "fail-default",
        "duplicate",
        "unknown-code",
        "retired-missing-demographics-code",
        "pass-with-missing-data",
        "duplicate-missing",
    ],
)
def test_result_rejects_inconsistent_verdicts(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _result(**fields)


def test_result_is_frozen_and_serializes_reasons_as_plain_codes() -> None:
    result = _result(passed=False, exclusion_reasons=["STUDY_NOT_RECRUITING", "AGE_BELOW_MINIMUM"])

    with pytest.raises(ValidationError):
        result.passed = True  # type: ignore[misc]
    assert result.model_dump(mode="json")["exclusion_reasons"] == [
        "STUDY_NOT_RECRUITING",
        "AGE_BELOW_MINIMUM",
    ]
