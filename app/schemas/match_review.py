"""Clinician sign-off on an AI eligibility recommendation (US-4.2): request, record and history.

A review never edits the match it reviews. It is an append-only record of what a clinician
decided about one evaluation (identified by its `evaluated_at`), and the match's review status is
derived on read from its latest review (decision D-10).
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
)

from app.schemas.pagination import Page

# Long enough for a clinical justification; bounded so a request cannot store megabytes.
REVIEW_REASON_MAX_LENGTH = 2000


class ReviewDecision(StrEnum):
    ACCEPTED = "ACCEPTED"
    # Disagrees with the AI's verdict; never replaces it (US-4.2 decision 3).
    REJECTED = "REJECTED"


class ReviewStatus(StrEnum):
    """Where a match stands with clinicians: pending until its current evaluation is reviewed."""

    PENDING_REVIEW = "PENDING_REVIEW"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


ReviewReason = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=REVIEW_REASON_MAX_LENGTH),
]


class MatchReviewCreate(BaseModel):
    decision: ReviewDecision
    reason: ReviewReason = Field(description="Why the reviewer accepts or rejects. Required.")
    evaluated_at: AwareDatetime = Field(
        description=(
            "The `evaluated_at` of the result the reviewer opened. The review is refused if the "
            "match has been re-evaluated since."
        )
    )


class MatchReviewInput(BaseModel):
    """Internal: one review as the repository stores it."""

    model_config = ConfigDict(frozen=True)

    trial_match_id: uuid.UUID
    decision: ReviewDecision
    reason: str
    reviewer_id: str
    reviewer_role: str
    evaluated_at: datetime
    # The MATCH_EVALUATED audit entry of the evaluation reviewed; None if it cannot be matched.
    evaluated_audit_entry_id: uuid.UUID | None


class MatchReviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    match_id: uuid.UUID = Field(validation_alias=AliasChoices("match_id", "trial_match_id"))
    decision: ReviewDecision
    reason: str
    reviewer_id: str
    reviewer_role: str
    reviewed_at: datetime
    evaluated_at: datetime = Field(description="The evaluation this review applies to.")


class PaginatedMatchReviewsResponse(Page[MatchReviewRead]):
    pass


class MatchReviewAuditSnapshot(BaseModel):
    """The `MATCH_REVIEWED` audit payload: what the human decided beside what the AI said."""

    review: MatchReviewRead
    patient_id: str
    nct_id: str
    ai_overall_status: str
    evaluated_audit_entry_id: uuid.UUID | None


def review_of_evaluation(
    latest: MatchReviewRead | None, evaluated_at: datetime
) -> MatchReviewRead | None:
    """The match's latest review if it applies to the current evaluation, else None.

    A review signs off one evaluation: once the match is re-evaluated, earlier reviews stay in
    its history but no longer describe the verdict shown.
    """
    if latest is None or latest.evaluated_at != evaluated_at:
        return None
    return latest


def review_status_of(latest: MatchReviewRead | None, evaluated_at: datetime) -> ReviewStatus:
    """PENDING_REVIEW unless the current evaluation has a review; then that review's decision."""
    review = review_of_evaluation(latest, evaluated_at)
    return ReviewStatus.PENDING_REVIEW if review is None else ReviewStatus(review.decision.value)
