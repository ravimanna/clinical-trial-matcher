"""Synthetic profile builder `app/services/synthetic_patient_profiles` (US-2.1). No database."""

from typing import Any, get_args

import pytest

from app.schemas.synthetic_patient import ScenarioName
from app.services.synthetic_patient_profiles import MIXED, SCENARIOS, build_profiles


def _batch(**overrides: Any) -> list[dict[str, Any]]:
    fields: dict[str, Any] = {"scenario": MIXED, "count": 20, "seed": 7, "start_number": 11}
    return build_profiles(**(fields | overrides)).model_dump(mode="json")["patients"]


def test_api_scenario_names_match_the_scenario_catalog() -> None:
    # ScenarioName lives in schemas (which may not import services); this keeps them in step.
    assert set(get_args(ScenarioName)) == set(SCENARIOS) | {MIXED}


def _workup_names(patient: dict[str, Any]) -> set[str]:
    return {b["name"] for b in patient["biomarkers"]} | {
        lab["name"] for lab in patient["lab_results"]
    }


@pytest.mark.parametrize("scenario", [*sorted(SCENARIOS), MIXED])
def test_every_scenario_generates_valid_sequential_patients(scenario: str) -> None:
    patients = _batch(scenario=scenario, count=15, start_number=42)

    assert [p["patient_id"] for p in patients] == [f"SYNTH-PT-{n:03d}" for n in range(42, 57)]
    assert all(p["conditions"] and p["lab_results"] and p["medications"] for p in patients)


def test_same_seed_is_reproducible_and_a_different_seed_is_not() -> None:
    assert _batch(seed=1) == _batch(seed=1)
    assert _batch(seed=1) != _batch(seed=2)


@pytest.mark.parametrize(
    ("scenario", "sex"), [("prostate", "MALE"), ("ovarian", "FEMALE"), ("breast", "FEMALE")]
)
def test_sex_specific_scenarios_respect_biological_sex(scenario: str, sex: str) -> None:
    assert {p["sex"] for p in _batch(scenario=scenario, count=30)} == {sex}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_biomarkers_and_regimen_are_consistent_with_the_subtype(scenario: str) -> None:
    subtypes = {
        display: (pinned, regimens) for display, _, pinned, regimens in SCENARIOS[scenario].subtypes
    }

    for patient in _batch(scenario=scenario, count=60, comorbidity_rate=0.0):
        pinned, regimens = subtypes[patient["conditions"][0]["display"]]
        results = {b["name"]: b["result"] for b in patient["biomarkers"]}
        # Every pinned result that is present (the key workup may be withheld) must match.
        assert {n: v for n, v in pinned.items() if n in results}.items() <= results.items()
        assert tuple(patient["medications"]) in regimens


def test_triple_negative_breast_cancer_is_never_receptor_positive() -> None:
    for patient in _batch(scenario="breast", count=60):
        if "triple-negative" in patient["conditions"][0]["display"]:
            assert {b["result"] for b in patient["biomarkers"]} == {"NEGATIVE"}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_missing_workup_rate_withholds_the_key_prescreen_result(scenario: str) -> None:
    key = SCENARIOS[scenario].key_workup

    always = _batch(scenario=scenario, missing_workup_rate=1.0)
    never = _batch(scenario=scenario, missing_workup_rate=0.0)

    assert not any(key in _workup_names(p) for p in always)
    assert all(key in _workup_names(p) for p in never)


def test_comorbidity_rate_controls_secondary_conditions() -> None:
    assert {len(p["conditions"]) for p in _batch(comorbidity_rate=0.0)} == {1}
    assert {len(p["conditions"]) for p in _batch(comorbidity_rate=1.0)} == {2}


def test_ckd_comorbidity_lowers_egfr_consistently() -> None:
    patients = _batch(scenario="nsclc", count=100, comorbidity_rate=1.0)
    ckd = [p for p in patients if p["conditions"][1]["code"] == "N18.4"]

    assert ckd, "seed produced no CKD patients; pick another seed"
    egfr = [lab["value"] for p in ckd for lab in p["lab_results"] if lab["name"] == "eGFR"]
    assert all(value < 30 for value in egfr)


def test_aml_patients_are_cytopenic() -> None:
    for patient in _batch(scenario="aml", comorbidity_rate=0.0):
        labs = {lab["name"]: lab["value"] for lab in patient["lab_results"]}
        assert labs["Absolute neutrophil count"] <= 1.0
        assert labs["Platelets"] <= 80


@pytest.mark.parametrize("overrides", [{"count": 0}, {"count": 101}, {"scenario": "glioblastoma"}])
def test_rejects_invalid_requests(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        build_profiles(
            **({"scenario": MIXED, "count": 5, "seed": 1, "start_number": 1} | overrides)
        )
