"""Deterministic builder of plausible, zero-PHI synthetic patient profiles (US-2.1).

Each profile comes from a scenario subtype (diagnosis, pinned biomarkers, a consistent regimen),
core and scenario-specific labs, and a ZIP-level US location. A fixed `seed` and `start_number`
always yield the same batch.

Some profiles deliberately lack the scenario's key pre-screen workup (`missing_workup_rate`) or
carry a common exclusion comorbidity (`comorbidity_rate`), so eligibility logic is exercised on
incomplete and disqualifying charts, not just clean ones.
"""

import random
from typing import Any

from app.schemas.synthetic_patient import (
    SYNTHETIC_PATIENT_ID_PREFIX,
    ScenarioName,
    SyntheticPatientSeedRequest,
)
from app.services.synthetic_patient_profiles.catalog import (
    COMORBIDITIES,
    CORE_LABS,
    CYTOPENIC_BOUNDS,
    ECOG_WEIGHTS,
    ICD10,
    LOCATIONS,
    MIXED,
    SCENARIOS,
)
from app.services.synthetic_patient_profiles.scenario import Scenario


def _measure(rng: random.Random, low: float, high: float) -> float:
    return round(rng.uniform(low, high), 1)


def _lab(name: str, loinc: str, value: float, unit: str) -> dict[str, Any]:
    return {"name": name, "loinc_code": loinc, "value": value, "unit": unit}


def _build_profile(
    rng: random.Random,
    scenario: Scenario,
    patient_id: str,
    *,
    missing_workup_rate: float,
    comorbidity_rate: float,
) -> dict[str, Any]:
    display, code, pinned, regimens = rng.choice(scenario.subtypes)
    conditions = [{"display": display, "code": code, "code_system": ICD10}]
    medications = list(rng.choice(regimens))
    overrides: dict[str, tuple[float, float]] = {}
    if rng.random() < comorbidity_rate:
        co_display, co_code, co_medication, overrides = rng.choice(COMORBIDITIES)
        conditions.append({"display": co_display, "code": co_code, "code_system": ICD10})
        if co_medication:
            medications.append(co_medication)

    # Draw every result (keeps the random stream stable), then let the subtype pin its own.
    biomarkers = [
        {"name": name, "result": pinned.get(name, rng.choice(results))}
        for name, results in scenario.biomarkers
    ]
    # Comorbidity overrides win over the cancer's own effect, which wins over normal ranges.
    cytopenic = CYTOPENIC_BOUNDS if scenario.cytopenic else {}
    lab_results = [
        _lab(
            name,
            loinc,
            _measure(rng, *(overrides.get(name) or cytopenic.get(name) or (low, high))),
            unit,
        )
        for name, loinc, low, high, unit in (*CORE_LABS, *scenario.extra_labs)
    ]

    # Withhold the key pre-screen result: matching must flag it as missing, not assume it.
    if rng.random() < missing_workup_rate:
        biomarkers = [b for b in biomarkers if b["name"] != scenario.key_workup]
        lab_results = [lab for lab in lab_results if lab["name"] != scenario.key_workup]

    city, state, zip_code, latitude, longitude = rng.choice(LOCATIONS)
    return {
        "patient_id": patient_id,
        "age_years": rng.randint(*scenario.age_range),
        "sex": rng.choice(scenario.sexes),
        "conditions": conditions,
        "biomarkers": biomarkers,
        "lab_results": lab_results,
        "medications": medications,
        "ecog_performance_status": rng.choices(range(len(ECOG_WEIGHTS)), ECOG_WEIGHTS)[0],
        "city": city,
        "state": state,
        "zip_code": zip_code,
        "latitude": latitude,
        "longitude": longitude,
    }


def build_profiles(
    *,
    scenario: ScenarioName,
    count: int,
    seed: int,
    start_number: int,
    missing_workup_rate: float = 0.2,
    comorbidity_rate: float = 0.15,
) -> SyntheticPatientSeedRequest:
    """Deterministically build `count` patients `SYNTH-PT-<start_number>...`, validated."""
    # count bounds are enforced by the SyntheticPatientSeedRequest validation below.
    # Kept for direct callers: the Literal type is not checked at runtime.
    if scenario != MIXED and scenario not in SCENARIOS:
        raise ValueError(
            f"Unknown scenario {scenario!r}; choose from {sorted(SCENARIOS)} or mixed."
        )
    rng = random.Random(seed)
    names = sorted(SCENARIOS)
    patients = [
        _build_profile(
            rng,
            SCENARIOS[rng.choice(names) if scenario == MIXED else scenario],
            f"{SYNTHETIC_PATIENT_ID_PREFIX}{start_number + offset:03d}",
            missing_workup_rate=missing_workup_rate,
            comorbidity_rate=comorbidity_rate,
        )
        for offset in range(count)
    ]
    # Validate against the seed contract, so a profile that could not be seeded is never returned.
    return SyntheticPatientSeedRequest.model_validate({"patients": patients})
