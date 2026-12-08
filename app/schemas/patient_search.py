"""Patient search contracts (US-3.4): one patient against the trial catalog.

Only the hard rules (US-2.2) exclude a trial before evaluation. Relevance (US-3.1) chooses which
trials are evaluated first and breaks ties in the result order; it never removes a trial. Every
result is an AI recommendation carrying its clinician review status (US-4.2).
"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.cohort_screening import CandidateSource, ExistingMatchRecord
from app.schemas.eligibility import EligibilityStatus, ReviewStatus
from app.schemas.study_site import (
    SITE_RADIUS_DEFAULT_MILES,
    SITE_RADIUS_MAX_MILES,
    DistanceBasis,
    NearestSiteStatus,
    StudySiteRead,
)
from app.schemas.synthetic_patient import (
    SYNTHETIC_PATIENT_ID_MAX_LENGTH,
    SYNTHETIC_PATIENT_ID_PATTERN,
)

# Decision D-13: the cap counts new stored evaluations (model or not); reused results do not
# count, so searching again continues down the relevance order.
PATIENT_SEARCH_DEFAULT_MAX_TRIALS = 10
PATIENT_SEARCH_MAX_TRIALS = 50
# Enough to compare realistic options; the trial's site endpoint (US-3.2) lists every site.
PATIENT_SEARCH_NEAREST_SITES = 3


class PatientSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: str = Field(
        pattern=SYNTHETIC_PATIENT_ID_PATTERN, max_length=SYNTHETIC_PATIENT_ID_MAX_LENGTH
    )
    max_trials: int = Field(
        default=PATIENT_SEARCH_DEFAULT_MAX_TRIALS,
        ge=1,
        le=PATIENT_SEARCH_MAX_TRIALS,
        description=(
            "Most new evaluations this search stores, taken in relevance order. Current results "
            "are reused and do not count; search again to evaluate trials beyond the cap."
        ),
    )
    radius_miles: float = Field(
        default=SITE_RADIUS_DEFAULT_MILES,
        gt=0,
        le=SITE_RADIUS_MAX_MILES,
        description="Radius for each trial's nearest recruiting sites (straight-line miles).",
    )


class PatientSearchPlan(BaseModel):
    """Internal result of the search rules, before any evaluation runs."""

    model_config = ConfigDict(frozen=True)

    reused: list[ExistingMatchRecord] = Field(default_factory=list)
    # Candidate trials needing a new evaluation, most relevant first.
    pending_nct_ids: list[str] = Field(default_factory=list)


class PatientSearchResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    match_id: uuid.UUID
    nct_id: str
    study_brief_title: str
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
    relevance_rank: int = Field(
        description=(
            "Position among every candidate trial by similarity of wording to the chart (1 = "
            "most similar; unranked trials follow the ranked ones). Orders results only: it is "
            "not eligibility."
        )
    )
    similarity: float | None = Field(
        description="Cosine similarity behind the rank; null when the trial is unranked."
    )
    nearest_sites: list[StudySiteRead] = Field(
        default_factory=list,
        description=(
            f"Up to {PATIENT_SEARCH_NEAREST_SITES} nearest recruiting sites within the radius, "
            "nearest first. Empty when none is within it or the patient's location is unknown "
            "(see `nearest_site_status`); the trial is still listed."
        ),
    )
    nearest_site_status: NearestSiteStatus
    sites_distance_unknown_count: int = Field(
        description=(
            "Recruiting sites with no usable recorded location, so not measured: never counted "
            "as out of range. The trial's site listing shows them."
        )
    )


class FailedTrial(BaseModel):
    model_config = ConfigDict(frozen=True)

    nct_id: str
    error_code: str | None


class PatientSearchAuditSnapshot(BaseModel):
    """The `PATIENT_SEARCH` ledger entry: the search's counts and which trials fell in each group.

    NCT IDs only; never the patient's location. Each stored evaluation has its own
    `MATCH_EVALUATED` entry, so verdicts are not repeated here.
    """

    model_config = ConfigDict(frozen=True)

    search: dict[str, Any]
    reused_nct_ids: list[str]
    evaluated_nct_ids: list[str]
    not_evaluated_nct_ids: list[str]
    result_nct_ids: list[str]


class PatientSearchRead(BaseModel):
    search_id: uuid.UUID
    patient_id: str
    searched_at: datetime
    max_trials: int
    radius_miles: float
    distance_basis: DistanceBasis = Field(
        default="STRAIGHT_LINE_MILES",
        description="Distances are straight-line miles, never driving distance.",
    )
    candidate_total: int = Field(
        description=(
            "Recruiting trials that passed the hard rules for this patient. Any not evaluated "
            "are counted in `not_evaluated_count`: not yet evaluated, never ineligible."
        )
    )
    ranking_applied: bool = Field(
        description=(
            "False when the chart could not be represented (provider unavailable or not "
            "configured): trials are then taken most recently synced first. Never excludes."
        )
    )
    reused_count: int
    evaluated_count: int
    failed: list[FailedTrial] = Field(
        default_factory=list,
        description="Trials whose evaluation failed upstream; nothing was stored for them.",
    )
    not_evaluated_count: int = Field(
        description=(
            "Candidate trials beyond `max_trials`: not yet evaluated, never implied ineligible. "
            "Search again to continue."
        )
    )
    ineligible_count: int = Field(
        description=(
            "Reused or evaluated trials found Ineligible: counted, not listed. They remain in "
            "the patient's match list."
        )
    )
    results: list[PatientSearchResult] = Field(
        default_factory=list,
        description=(
            "Eligible, then Potentially Eligible; then fewest missing-workup flags; then "
            "relevance; then NCT ID. Never ordered by model confidence."
        ),
    )
