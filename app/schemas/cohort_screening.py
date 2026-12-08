"""Cohort screening contracts (US-3.3): one trial against the synthetic patient registry.

Only the hard rules (US-2.2) exclude a patient before evaluation. Ranking chooses who is
evaluated first and distance orders the shortlist; neither ever removes a candidate. Every
shortlisted verdict is an AI recommendation carrying its clinician review status (US-4.2).
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.eligibility import (
    EligibilityStatus,
    PatientClinicalContext,
    PreFilterExclusionReason,
    ReviewStatus,
    TrialMatchSummaryRead,
)
from app.schemas.study import NCT_ID_MAX_LENGTH, NCT_ID_PATTERN
from app.schemas.study_site import (
    SITE_RADIUS_DEFAULT_MILES,
    SITE_RADIUS_MAX_MILES,
    DistanceBasis,
    NearestSiteStatus,
    StudySiteRead,
)

# Decision D-13: the cap counts new stored evaluations (model or not), so it bounds writes as
# well as model cost; reused results do not count, so running again continues the screening.
COHORT_SCREENING_DEFAULT_MAX_CANDIDATES = 20
COHORT_SCREENING_MAX_CANDIDATES = 50


class CohortScreeningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nct_id: str = Field(pattern=NCT_ID_PATTERN, max_length=NCT_ID_MAX_LENGTH)
    max_candidates: int = Field(
        default=COHORT_SCREENING_DEFAULT_MAX_CANDIDATES,
        ge=1,
        le=COHORT_SCREENING_MAX_CANDIDATES,
        description=(
            "Most new evaluations this run stores. Current results are reused and do not count; "
            "run again to evaluate candidates beyond the cap."
        ),
    )
    radius_miles: float = Field(
        default=SITE_RADIUS_DEFAULT_MILES,
        gt=0,
        le=SITE_RADIUS_MAX_MILES,
        description="Radius for each candidate's nearest recruiting site (straight-line miles).",
    )


class PatientLocation(BaseModel):
    """Internal: a patient's recorded location, used only to measure site distance.

    Deliberately a separate record from `PatientClinicalContext`, which is what reaches the AI
    provider: location never travels with the chart.
    """

    model_config = ConfigDict(frozen=True)

    zip_code: str | None = None
    latitude: float | None = None
    longitude: float | None = None


class ScreeningPatientRecord(BaseModel):
    """Internal transfer record: one registry patient as screening reads it."""

    model_config = ConfigDict(frozen=True)

    synthetic_patient_id: uuid.UUID
    chart: PatientClinicalContext
    location: PatientLocation


class ExistingMatchRecord(BaseModel):
    """Internal: a stored match, with the fingerprints of the inputs it judged.

    Built with `model_validate()` from a `TrialMatch` loaded with its summary columns, as for
    `TrialMatchSummaryRead`, which becomes `summary`.
    """

    model_config = ConfigDict(frozen=True, from_attributes=True)

    summary: TrialMatchSummaryRead
    evaluated_patient_sha256: str | None = None
    evaluated_study_sha256: str | None = None
    reasoning_version: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_stored_match(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return data
        return {
            "summary": TrialMatchSummaryRead.model_validate(data),
            "evaluated_patient_sha256": data.evaluated_patient_sha256,
            "evaluated_study_sha256": data.evaluated_study_sha256,
            "reasoning_version": data.reasoning_version,
        }


class ScreeningPlan(BaseModel):
    """Internal result of the screening rules, before any evaluation runs."""

    model_config = ConfigDict(frozen=True)

    excluded_patient_ids: list[str] = Field(default_factory=list)
    excluded_by_reason: dict[PreFilterExclusionReason, int] = Field(default_factory=dict)
    reused: list[ExistingMatchRecord] = Field(default_factory=list)
    # Candidates needing a new evaluation, in the order they should be evaluated.
    pending_patient_ids: list[str] = Field(default_factory=list)


class CandidateSource(StrEnum):
    EVALUATED = "EVALUATED"  # evaluated and stored by this run
    REUSED = "REUSED"  # a current stored result, not re-evaluated


class ShortlistEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    match_id: uuid.UUID
    patient_id: str
    overall_status: EligibilityStatus
    missing_information_flags: list[str] = Field(default_factory=list)
    evaluated_at: datetime
    is_stale: bool
    review_status: ReviewStatus = Field(
        description=(
            "PENDING_REVIEW until a clinician reviews this evaluation, then ACCEPTED or REJECTED. "
            "A reused result keeps its review; a REJECTED one is not eligible for referral."
        )
    )
    source: CandidateSource
    nearest_site: StudySiteRead | None = Field(
        description=(
            "The nearest recruiting site within the radius. Null when none is within it or the "
            "patient's location is unknown (see `nearest_site_status`); the candidate is still "
            "shortlisted, after those with a site."
        )
    )
    nearest_site_status: NearestSiteStatus


class FailedCandidate(BaseModel):
    model_config = ConfigDict(frozen=True)

    patient_id: str
    error_code: str | None


class CohortScreeningAuditSnapshot(BaseModel):
    """The `COHORT_SCREENING` ledger entry: the run's counts and who fell in each group.

    Synthetic patient IDs only; never a location. Each stored evaluation has its own
    `MATCH_EVALUATED` entry, so verdicts are not repeated here.
    """

    model_config = ConfigDict(frozen=True)

    screening: dict[str, Any]
    excluded_patient_ids: list[str]
    reused_patient_ids: list[str]
    evaluated_patient_ids: list[str]
    not_evaluated_patient_ids: list[str]
    shortlisted_patient_ids: list[str]


class CohortScreeningRead(BaseModel):
    screening_id: uuid.UUID
    nct_id: str
    study_brief_title: str
    screened_at: datetime
    max_candidates: int
    radius_miles: float
    distance_basis: DistanceBasis = Field(
        default="STRAIGHT_LINE_MILES",
        description="Distances are straight-line miles, never driving distance.",
    )
    registry_total: int = Field(description="Every patient in the registry was screened.")
    excluded_count: int = Field(
        description="Patients ruled out by a recorded hard-rule fact (US-2.2); not stored."
    )
    excluded_by_reason: dict[PreFilterExclusionReason, int] = Field(
        description="Excluded patients per reason; a patient may fail several rules."
    )
    candidate_total: int = Field(description="Patients the hard rules did not exclude.")
    reused_count: int
    evaluated_count: int
    failed: list[FailedCandidate] = Field(
        default_factory=list,
        description="Candidates whose evaluation failed upstream; nothing was stored for them.",
    )
    not_evaluated_count: int = Field(
        description=(
            "Candidates beyond `max_candidates`: not yet evaluated, never implied ineligible. "
            "Run again to continue."
        )
    )
    ranking_applied: bool = Field(
        description=(
            "Whether candidates beyond the cap were chosen by similarity of the chart to the "
            "trial; otherwise in patient ID order. Ranking never excludes anyone."
        )
    )
    ineligible_count: int = Field(description="Reused or evaluated candidates found Ineligible.")
    shortlist: list[ShortlistEntry] = Field(
        default_factory=list,
        description=(
            "Eligible, then Potentially Eligible; then fewest missing-workup flags; then nearest "
            "recruiting site; then patient ID. Never ordered by model confidence."
        ),
    )
