"""Eligibility contracts.

- Deterministic pre-filter results (US-2.2).
- Clause-by-clause LLM reasoning (US-2.3): the inputs sent to the reasoner, and the structured
  output contract it must return, including the deterministic clinical-safety guardrail.
- Persisted single-pair evaluations (US-2.4): request, internal upsert record, and read DTOs.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import AliasPath, BaseModel, ConfigDict, Field, computed_field, model_validator

from app.schemas.pagination import Page
from app.schemas.study import NCT_ID_MAX_LENGTH, NCT_ID_PATTERN
from app.schemas.synthetic_patient import (
    SYNTHETIC_PATIENT_ID_PATTERN,
    PatientBiomarker,
    PatientCondition,
    PatientLabResult,
)


class PreFilterExclusionReason(StrEnum):
    """Hard, rule-based exclusions decided from recorded facts, without any LLM reasoning."""

    STUDY_NOT_RECRUITING = "STUDY_NOT_RECRUITING"
    AGE_BELOW_MINIMUM = "AGE_BELOW_MINIMUM"
    AGE_ABOVE_MAXIMUM = "AGE_ABOVE_MAXIMUM"
    SEX_MISMATCH = "SEX_MISMATCH"


class MissingDemographic(StrEnum):
    """A demographic the study restricts on but the chart does not record: a data gap to fill,
    never an exclusion, so a charting omission cannot cost the patient a trial."""

    AGE = "AGE"
    SEX = "SEX"

    @property
    def flag(self) -> str:
        """The missing-information flag shown to the coordinator, naming what to record."""
        return f"{self.value.capitalize()} not recorded in chart"


def _has_duplicates(items: list[Any]) -> bool:
    return len(set(items)) != len(items)


class PreFilterResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    exclusion_reasons: list[PreFilterExclusionReason] = Field(default_factory=list)
    missing_demographics: list[MissingDemographic] = Field(default_factory=list)
    patient_id: str
    nct_id: str

    @property
    def excluded(self) -> bool:
        """A recorded fact rules the patient out (as opposed to data merely being missing)."""
        return bool(self.exclusion_reasons)

    @model_validator(mode="after")
    def _verdict_matches_findings(self) -> "PreFilterResult":
        # A pass with findings, or a fail without them, would be an unexplainable audit record.
        has_findings = bool(self.exclusion_reasons or self.missing_demographics)
        if self.passed and has_findings:
            raise ValueError("A passing pre-filter result must not carry findings.")
        if not self.passed and not has_findings:
            raise ValueError("A failing pre-filter result must state at least one finding.")
        if _has_duplicates(self.exclusion_reasons) or _has_duplicates(self.missing_demographics):
            raise ValueError("Pre-filter findings must not repeat.")
        return self


# --- Clause-by-clause clinical reasoning (US-2.3) ---------------------------------------------


class EligibilityStatus(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    POTENTIALLY_ELIGIBLE = "POTENTIALLY_ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"


class ClauseType(StrEnum):
    INCLUSION = "INCLUSION"
    EXCLUSION = "EXCLUSION"


class ClauseStatus(StrEnum):
    SATISFIED = "SATISFIED"
    VIOLATED = "VIOLATED"
    UNKNOWN_NEEDS_LABS = "UNKNOWN_NEEDS_LABS"


class ClauseEvaluation(BaseModel):
    """One atomic inclusion/exclusion criterion judged against the patient chart."""

    model_config = ConfigDict(extra="forbid")

    clause_type: ClauseType
    criterion_text: str = Field(min_length=1)
    status: ClauseStatus
    # An explicit chart citation, or "Not documented in chart"; never an inferred value.
    patient_evidence: str = Field(min_length=1)


CLAUSE_COVERAGE_FLAGS: dict[ClauseType, str] = {
    ClauseType.INCLUSION: "No inclusion criteria were evaluated",
    ClauseType.EXCLUSION: "No exclusion criteria were evaluated",
}
CRITERIA_UNAVAILABLE_FLAG = "Trial eligibility criteria text unavailable"
MODEL_REPORTED_CONFIDENCE_DESCRIPTION = (
    "The model's self-reported confidence in overall_status. Uncalibrated: not a probability. "
    "Null when no model produced the verdict."
)


class TrialClinicalAssessment(BaseModel):
    """Structured LLM verdict for one (trial, patient) pair, with a deterministic safety floor."""

    model_config = ConfigDict(extra="forbid")

    overall_status: EligibilityStatus
    model_reported_confidence: float | None = Field(
        default=None, ge=0.0, le=1.0, description=MODEL_REPORTED_CONFIDENCE_DESCRIPTION
    )
    summary_rationale: str = Field(min_length=1)
    clause_evaluations: list[ClauseEvaluation] = Field(default_factory=list)
    missing_information_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _apply_clinical_safety_guardrail(self) -> "TrialClinicalAssessment":
        # The LLM's own overall verdict is never trusted over its clause findings. A false-positive
        # ELIGIBLE could route a patient to enrollment while a violated exclusion or an unperformed
        # required test (labs, LVEF, imaging) is unresolved, so the verdict is capped
        # deterministically. A violation outranks missing data: it already rules the patient out.
        statuses = {clause.status for clause in self.clause_evaluations}
        if ClauseStatus.VIOLATED in statuses:
            self.overall_status = EligibilityStatus.INELIGIBLE
        elif ClauseStatus.UNKNOWN_NEEDS_LABS in statuses or self.missing_information_flags:
            self.overall_status = EligibilityStatus.POTENTIALLY_ELIGIBLE
        elif self.overall_status is EligibilityStatus.ELIGIBLE:
            # "Every clause satisfied" is vacuously true when the model evaluated none: an
            # ELIGIBLE that checked no inclusion or no exclusion criterion is unsupported.
            evaluated = {clause.clause_type for clause in self.clause_evaluations}
            uncovered = [CLAUSE_COVERAGE_FLAGS[t] for t in ClauseType if t not in evaluated]
            if uncovered:
                self.missing_information_flags = uncovered
                self.overall_status = EligibilityStatus.POTENTIALLY_ELIGIBLE
        return self


class TrialCriteriaContext(BaseModel):
    """Internal transfer record: the trial fields the reasoner needs (built from a `Study`)."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    nct_id: str
    brief_title: str
    conditions: list[str] = Field(default_factory=list)
    eligibility_criteria_raw: str | None = None
    min_age_years: int | None = None
    max_age_years: int | None = None
    sex: str


class PatientClinicalContext(BaseModel):
    """Internal transfer record: the chart fields the reasoner needs (built from a patient).

    Location (city, zip, coordinates) is deliberately absent: it is irrelevant to clinical
    criteria, so it is never sent to the LLM provider.
    """

    model_config = ConfigDict(from_attributes=True, frozen=True)

    patient_id: str
    age_years: int | None = None
    sex: str | None = None
    conditions: list[PatientCondition] = Field(default_factory=list)
    biomarkers: list[PatientBiomarker] = Field(default_factory=list)
    lab_results: list[PatientLabResult] = Field(default_factory=list)
    medications: list[str] = Field(default_factory=list)
    ecog_performance_status: int | None = None


# --- Persisted single-pair evaluations (US-2.4) -----------------------------------------------


class EligibilityEvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: str = Field(pattern=SYNTHETIC_PATIENT_ID_PATTERN, max_length=64)
    nct_id: str = Field(pattern=NCT_ID_PATTERN, max_length=NCT_ID_MAX_LENGTH)
    force_llm: bool = Field(
        default=False,
        description=(
            "Run LLM clause reasoning even when the deterministic pre-filter fails. The stored "
            "verdict stays INELIGIBLE: a failed hard rule is never overridden."
        ),
    )


class TrialMatchUpsertInput(BaseModel):
    """Internal transfer record from the service to the repository; names match the columns."""

    model_config = ConfigDict(frozen=True)

    synthetic_patient_id: uuid.UUID
    study_id: uuid.UUID
    prefilter_passed: bool
    prefilter_exclusion_reasons: list[str] = Field(default_factory=list)
    overall_status: str
    model_reported_confidence: float | None = None
    summary_rationale: str
    clause_evaluations: list[dict[str, Any]] = Field(default_factory=list)
    missing_information_flags: list[str] = Field(default_factory=list)
    llm_model: str | None = None
    force_llm: bool = False
    evaluated_at: datetime


class ReviewStatus(StrEnum):
    # Only PENDING_REVIEW exists until clinician sign-off (US-4.2) adds the signed outcomes.
    PENDING_REVIEW = "PENDING_REVIEW"


class TrialMatchSummaryRead(BaseModel):
    """List entry. Built from a `TrialMatch` whose patient and study are eagerly loaded.

    `patient_id` / `nct_id` are the natural keys, read through the relationships; the row's own
    foreign keys are internal UUIDs and never exposed.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    patient_id: str = Field(validation_alias=AliasPath("synthetic_patient", "patient_id"))
    nct_id: str = Field(validation_alias=AliasPath("study", "nct_id"))
    study_brief_title: str = Field(validation_alias=AliasPath("study", "brief_title"))
    prefilter_passed: bool
    prefilter_exclusion_reasons: list[PreFilterExclusionReason] = Field(default_factory=list)
    overall_status: EligibilityStatus
    model_reported_confidence: float | None = Field(
        description=MODEL_REPORTED_CONFIDENCE_DESCRIPTION
    )
    missing_information_flags: list[str] = Field(default_factory=list)
    llm_model: str | None
    force_llm: bool
    evaluated_at: datetime
    updated_at: datetime
    # Inputs to is_stale only; excluded from every response and audit snapshot.
    study_last_synced_at: datetime = Field(
        validation_alias=AliasPath("study", "last_synced_at"), exclude=True
    )
    patient_updated_at: datetime = Field(
        validation_alias=AliasPath("synthetic_patient", "updated_at"), exclude=True
    )

    @computed_field(
        description=(
            "True when the study was re-synced or the patient chart updated after this "
            "evaluation: the verdict may no longer reflect current data. Re-evaluate before use."
        )
    )
    @property
    def is_stale(self) -> bool:
        return max(self.study_last_synced_at, self.patient_updated_at) > self.evaluated_at

    @computed_field(
        description="Every verdict is an unreviewed AI recommendation until clinician sign-off."
    )
    @property
    def review_status(self) -> ReviewStatus:
        return ReviewStatus.PENDING_REVIEW


class TrialMatchRead(TrialMatchSummaryRead):
    summary_rationale: str
    clause_evaluations: list[ClauseEvaluation] = Field(default_factory=list)


class PaginatedTrialMatchesResponse(Page[TrialMatchSummaryRead]):
    pass
