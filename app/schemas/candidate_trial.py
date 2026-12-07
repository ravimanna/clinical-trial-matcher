"""Candidate-trial retrieval contracts (US-3.1).

A candidate trial is one the hard rules (US-2.2) did not exclude for the patient. Candidates are
ordered by similarity of wording to the patient's chart; that order is never a judgment of
eligibility, and a candidate beyond the requested page is "not yet evaluated", never ineligible.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.eligibility import MissingDemographic
from app.schemas.pagination import Page


class TrialCandidateRecord(BaseModel):
    """Internal transfer record: a trial's hard-rule facts and its distance to the patient query.

    `cosine_distance` is None when the trial has no searchable representation, or when the
    patient query could not be embedded.
    """

    model_config = ConfigDict(from_attributes=True, frozen=True)

    nct_id: str
    brief_title: str
    overall_status: str
    conditions: list[str] = Field(default_factory=list)
    sex: str
    min_age_years: int | None = None
    max_age_years: int | None = None
    last_synced_at: datetime
    cosine_distance: float | None = None


class CandidateTrialRead(BaseModel):
    model_config = ConfigDict(frozen=True)

    nct_id: str
    brief_title: str
    conditions: list[str] = Field(default_factory=list)
    is_ranked: bool = Field(
        description=(
            "False when the trial has no searchable representation yet (or ranking was "
            "unavailable): it is listed after the ranked trials, never dropped."
        )
    )
    similarity: float | None = Field(
        description=(
            "Cosine similarity of the trial's wording to the patient's chart (1 = identical "
            "wording). Orders candidates only: it is not eligibility, and not a probability. "
            "Null when unranked."
        )
    )
    missing_demographics: list[MissingDemographic] = Field(
        default_factory=list,
        description=(
            "Demographics the trial restricts on but the chart lacks. The trial is kept, not "
            "excluded; record these before evaluation."
        ),
    )


class CandidateTrialSelection(BaseModel):
    """Internal result of retrieval: every candidate trial, most relevant first."""

    model_config = ConfigDict(frozen=True)

    candidates: list[CandidateTrialRead] = Field(default_factory=list)
    scanned: int  # trials the SQL pre-step returned, before the hard rules
    ranking_applied: bool


class PaginatedCandidateTrialsResponse(Page[CandidateTrialRead]):
    total: int = Field(
        description=(
            "Trials that passed the hard rules for this patient. Trials beyond this page are "
            "not yet evaluated, not ineligible."
        )
    )
    ranked_total: int = Field(description="How many of `total` have a similarity ranking.")
    ranking_applied: bool = Field(
        description=(
            "False when the patient's chart could not be represented (provider unavailable or "
            "not configured): every candidate is then listed unranked, most recently synced first."
        )
    )
