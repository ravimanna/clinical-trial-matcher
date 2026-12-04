"""Synthetic patient registry contracts (US-2.1).

Every inbound model forbids unknown keys: a stray `name`, `dob`, `mrn`, or `ssn` field is a 422,
not silently dropped, so real identifiers can never be smuggled into the zero-PHI registry.
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.pagination import Page

# The `SYNTH-` prefix makes every record unmistakable for a real medical record number.
SYNTHETIC_PATIENT_ID_PREFIX = "SYNTH-PT-"
SYNTHETIC_PATIENT_ID_PATTERN = rf"^{SYNTHETIC_PATIENT_ID_PREFIX}[A-Za-z0-9_-]+$"
# Mirrors synthetic_patients.patient_id (String(64)).
SYNTHETIC_PATIENT_ID_MAX_LENGTH = 64
MAX_SEED_BATCH_SIZE = 100

# Kept in step with app/domain/synthetic_patient_profiles SCENARIOS (asserted by a test);
# declared here because schemas may not import domain.
ScenarioName = Literal["nsclc", "breast", "prostate", "colorectal", "ovarian", "aml", "mixed"]

# Uppercase to match the normalized ClinicalTrials.gov `Study.sex` values (US-2.2 pre-filter).
PatientSex = Literal["MALE", "FEMALE"]

_STRICT = ConfigDict(extra="forbid")


class PatientCondition(BaseModel):
    """FHIR `Condition`-aligned diagnosis."""

    model_config = _STRICT

    display: str = Field(min_length=1, max_length=200)
    code: str | None = Field(default=None, max_length=50)
    code_system: str | None = Field(default=None, max_length=100)
    clinical_status: Literal["active", "recurrence", "remission", "resolved"] = "active"


class PatientBiomarker(BaseModel):
    """FHIR `Observation`-aligned molecular or IHC biomarker result."""

    model_config = _STRICT

    name: str = Field(min_length=1, max_length=100)
    result: str = Field(min_length=1, max_length=100)
    value: float | None = None
    unit: str | None = Field(default=None, max_length=50)


class PatientLabResult(BaseModel):
    """FHIR `Observation`-aligned quantitative lab or imaging measurement."""

    model_config = _STRICT

    name: str = Field(min_length=1, max_length=100)
    loinc_code: str | None = Field(default=None, max_length=20)
    value: float
    unit: str | None = Field(default=None, max_length=50)


class SyntheticPatientSeedItem(BaseModel):
    model_config = _STRICT

    # Lengths mirror the synthetic_patients columns, so oversized input is a 422, not a DB error.
    patient_id: str = Field(
        pattern=SYNTHETIC_PATIENT_ID_PATTERN, max_length=SYNTHETIC_PATIENT_ID_MAX_LENGTH
    )
    age_years: int | None = Field(default=None, ge=0, le=120)
    sex: PatientSex | None = None
    conditions: list[PatientCondition] = Field(default_factory=list)
    biomarkers: list[PatientBiomarker] = Field(default_factory=list)
    lab_results: list[PatientLabResult] = Field(default_factory=list)
    medications: list[str] = Field(default_factory=list)
    # ECOG scale is 0 (fully active) .. 5 (dead).
    ecog_performance_status: int | None = Field(default=None, ge=0, le=5)
    city: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=50)
    zip_code: str | None = Field(default=None, max_length=20)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)


class SyntheticPatientSeedRequest(BaseModel):
    model_config = _STRICT

    patients: list[SyntheticPatientSeedItem] = Field(min_length=1, max_length=MAX_SEED_BATCH_SIZE)

    @model_validator(mode="after")
    def _reject_duplicate_patient_ids(self) -> "SyntheticPatientSeedRequest":
        # A repeated ID would be upserted (and audited) twice, misreporting created/updated.
        ids = [patient.patient_id for patient in self.patients]
        if len(ids) != len(set(ids)):
            raise ValueError("patients must not contain duplicate patient_id values.")
        return self


class SyntheticPatientGenerateRequest(BaseModel):
    model_config = _STRICT

    scenario: ScenarioName = Field(
        default="mixed", description="Cancer type template; `mixed` picks one per patient."
    )
    count: int = Field(default=10, ge=1, le=MAX_SEED_BATCH_SIZE)
    seed: int | None = Field(
        default=None,
        ge=0,
        description="Same seed on the same registry state reproduces the batch; omit for random.",
    )
    missing_workup_rate: float = Field(
        default=0.2,
        ge=0,
        le=1,
        description="Share of patients missing the scenario's key pre-screen test (e.g. PD-L1).",
    )
    comorbidity_rate: float = Field(
        default=0.15,
        ge=0,
        le=1,
        description="Share of patients with a common trial-exclusion comorbidity.",
    )


class SyntheticPatientUpsertInput(BaseModel):
    """Internal transfer record from the service to the repository (JSON-native clinical lists)."""

    model_config = ConfigDict(frozen=True)

    patient_id: str
    age_years: int | None = None
    sex: str | None = None
    conditions: list[dict[str, Any]] = Field(default_factory=list)
    biomarkers: list[dict[str, Any]] = Field(default_factory=list)
    lab_results: list[dict[str, Any]] = Field(default_factory=list)
    medications: list[str] = Field(default_factory=list)
    ecog_performance_status: int | None = None
    city: str | None = None
    state: str | None = None
    zip_code: str | None = None
    latitude: float | None = None
    longitude: float | None = None


class SyntheticPatientSummaryRead(BaseModel):
    """Directory entry: demographics and location only, no bulky clinical arrays."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    patient_id: str
    age_years: int | None
    sex: str | None
    ecog_performance_status: int | None
    city: str | None
    state: str | None
    zip_code: str | None
    latitude: float | None
    longitude: float | None
    updated_at: datetime


class SyntheticPatientRead(SyntheticPatientSummaryRead):
    conditions: list[PatientCondition] = Field(default_factory=list)
    biomarkers: list[PatientBiomarker] = Field(default_factory=list)
    lab_results: list[PatientLabResult] = Field(default_factory=list)
    medications: list[str] = Field(default_factory=list)
    created_at: datetime


class SyntheticPatientSeedResult(BaseModel):
    seeded_count: int
    created_count: int
    updated_count: int
    patients: list[SyntheticPatientSummaryRead] = Field(default_factory=list)


class SyntheticPatientGenerateResult(SyntheticPatientSeedResult):
    seed: int = Field(description="The seed used; pass it again to reproduce this batch.")


class PaginatedSyntheticPatientsResponse(Page[SyntheticPatientSummaryRead]):
    pass
