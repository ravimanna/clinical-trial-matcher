"""Review records and the review status derived from them on read (US-4.2, decision D-10).

Pure unit tests over `app/schemas/match_review.py`: no database.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.schemas import MatchReviewCreate, MatchReviewRead, ReviewDecision, ReviewStatus
from app.schemas.match_review import (
    REVIEW_REASON_MAX_LENGTH,
    review_of_evaluation,
    review_status_of,
)

EVALUATED_AT = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def _review(decision: ReviewDecision, evaluated_at: datetime = EVALUATED_AT) -> MatchReviewRead:
    return MatchReviewRead(
        id=uuid.uuid4(),
        match_id=uuid.uuid4(),
        decision=decision,
        reason="Checked.",
        reviewer_id="dr-synthetic",
        reviewer_role="PHYSICIAN",
        reviewed_at=evaluated_at + timedelta(hours=1),
        evaluated_at=evaluated_at,
    )


def test_a_match_without_reviews_is_pending() -> None:
    assert review_of_evaluation(None, EVALUATED_AT) is None
    assert review_status_of(None, EVALUATED_AT) is ReviewStatus.PENDING_REVIEW


@pytest.mark.parametrize("decision", list(ReviewDecision))
def test_a_review_of_the_current_evaluation_sets_the_status(decision: ReviewDecision) -> None:
    review = _review(decision)

    assert review_of_evaluation(review, EVALUATED_AT) == review
    assert review_status_of(review, EVALUATED_AT) == ReviewStatus(decision.value)


@pytest.mark.parametrize("decision", list(ReviewDecision))
def test_a_review_of_an_earlier_evaluation_leaves_the_match_pending(
    decision: ReviewDecision,
) -> None:
    review = _review(decision, evaluated_at=EVALUATED_AT - timedelta(days=1))

    assert review_of_evaluation(review, EVALUATED_AT) is None
    assert review_status_of(review, EVALUATED_AT) is ReviewStatus.PENDING_REVIEW


def test_every_decision_is_a_review_status() -> None:
    # The status mirrors the decision by value; a new decision without a status would break it.
    assert {d.value for d in ReviewDecision} < {s.value for s in ReviewStatus}


def test_the_reason_is_trimmed_and_required() -> None:
    request = MatchReviewCreate.model_validate(
        {"decision": "ACCEPTED", "reason": "  Checked.  ", "evaluated_at": EVALUATED_AT}
    )

    assert request.reason == "Checked."
    for reason in ("", "   ", "x" * (REVIEW_REASON_MAX_LENGTH + 1)):
        with pytest.raises(ValidationError):
            MatchReviewCreate.model_validate(
                {"decision": "ACCEPTED", "reason": reason, "evaluated_at": EVALUATED_AT}
            )


def test_the_evaluation_seen_must_carry_a_timezone() -> None:
    # A naive time cannot be compared with the stored instant, so it is refused, not guessed.
    with pytest.raises(ValidationError):
        MatchReviewCreate.model_validate(
            {"decision": "ACCEPTED", "reason": "Checked.", "evaluated_at": "2026-12-08T09:00:00"}
        )
