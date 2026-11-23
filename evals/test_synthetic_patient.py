"""Synthetic patient seed contracts (US-2.1): strict IDs, PII rejection, bounds. No database."""

from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas import SyntheticPatientSeedItem, SyntheticPatientSeedRequest
from evals.helpers import load_core_scenarios


def _item(**overrides: Any) -> dict[str, Any]:
    return {"patient_id": "SYNTH-PT-900", "age_years": 50, "sex": "FEMALE", **overrides}


def test_core_scenarios_file_pins_the_ten_reference_patients() -> None:
    request = load_core_scenarios()

    assert [p.patient_id for p in request.patients] == [f"SYNTH-PT-{n:03d}" for n in range(1, 11)]


def test_seed_fixture_covers_the_planned_clinical_scenarios() -> None:
    patients = {p.patient_id: p for p in load_core_scenarios().patients}
    lab_names = {pid: {lab.name for lab in p.lab_results} for pid, p in patients.items()}
    biomarker_names = {pid: {b.name for b in p.biomarkers} for pid, p in patients.items()}

    assert any("ejection fraction" in n for n in lab_names["SYNTH-PT-001"])
    assert not any("ejection fraction" in n for n in lab_names["SYNTH-PT-002"])
    assert "PD-L1" not in biomarker_names["SYNTH-PT-003"]
    assert (patients["SYNTH-PT-004"].age_years, patients["SYNTH-PT-005"].age_years) == (18, 75)
    assert {p.sex for p in patients.values()} == {"MALE", "FEMALE"}
    assert patients["SYNTH-PT-008"].ecog_performance_status == 3
    assert all(p.latitude is not None and p.zip_code for p in patients.values())


@pytest.mark.parametrize(
    "patient_id", ["PT-001", "SYNTH-PT-", "synth-pt-001", "SYNTH-PT-0 1", "SYNTH-PT-" + "9" * 56]
)
def test_rejects_non_synthetic_patient_ids(patient_id: str) -> None:
    with pytest.raises(ValidationError, match="patient_id"):
        SyntheticPatientSeedItem.model_validate(_item(patient_id=patient_id))


@pytest.mark.parametrize("pii_key", ["name", "dob", "mrn", "ssn", "address", "email"])
def test_rejects_stray_pii_fields_on_the_patient(pii_key: str) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        SyntheticPatientSeedItem.model_validate(_item(**{pii_key: "redacted"}))


@pytest.mark.parametrize(
    "nested",
    [
        {"conditions": [{"display": "Breast cancer", "patient_name": "x"}]},
        {"biomarkers": [{"name": "HER2", "result": "POSITIVE", "mrn": "x"}]},
        {"lab_results": [{"name": "Hemoglobin", "value": 13.0, "ordering_provider": "x"}]},
    ],
)
def test_rejects_stray_fields_inside_clinical_lists(nested: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        SyntheticPatientSeedItem.model_validate(_item(**nested))


@pytest.mark.parametrize(
    "field_value",
    [
        {"age_years": -1},
        {"age_years": 121},
        {"ecog_performance_status": -1},
        {"ecog_performance_status": 6},
        {"sex": "male"},
        {"latitude": 91.0},
        {"longitude": -181.0},
        {"zip_code": "1" * 21},
    ],
)
def test_rejects_out_of_range_values(field_value: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SyntheticPatientSeedItem.model_validate(_item(**field_value))


def test_accepts_boundary_values_and_missing_optional_data() -> None:
    lower = SyntheticPatientSeedItem.model_validate(_item(age_years=0, ecog_performance_status=0))
    upper = SyntheticPatientSeedItem.model_validate(_item(age_years=120, ecog_performance_status=5))
    sparse = SyntheticPatientSeedItem.model_validate({"patient_id": "SYNTH-PT-901"})

    assert (lower.age_years, upper.age_years) == (0, 120)
    assert (sparse.age_years, sparse.sex, sparse.conditions) == (None, None, [])


@pytest.mark.parametrize(
    "patients",
    [
        [],
        [_item(patient_id=f"SYNTH-PT-{n}") for n in range(101)],
        [_item(), _item()],
    ],
    ids=["empty", "over-100", "duplicate-ids"],
)
def test_rejects_invalid_batches(patients: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        SyntheticPatientSeedRequest.model_validate({"patients": patients})


def test_request_rejects_unknown_top_level_keys() -> None:

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        SyntheticPatientSeedRequest.model_validate({"patients": [_item()], "source_ehr": "x"})
