"""Clinician sign-off rules (US-4.2): who may review, and which evaluation a review applies to.

Pure unit tests over `app.domain.review_policy.py`: no database.
"""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.exceptions import DomainError, PermissionDeniedError
from app.domain.review_policy import check_review_applies, check_reviewer_role
from app.schemas import ReviewDecision

EVALUATED_AT = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize("role", ["PHYSICIAN", "COORDINATOR"])
def test_clinical_roles_may_review(role: str) -> None:
    check_reviewer_role(role)


@pytest.mark.parametrize("role", ["RECRUITER", "physician", "SYSTEM", ""])
def test_any_other_role_is_refused(role: str) -> None:
    # Exact match: a role header is not case-folded into a clinical one.
    with pytest.raises(PermissionDeniedError) as refused:
        check_reviewer_role(role)

    assert refused.value.error_code == "REVIEWER_ROLE_NOT_PERMITTED"


@pytest.mark.parametrize("decision", list(ReviewDecision))
def test_a_review_of_the_current_fresh_evaluation_applies(decision: ReviewDecision) -> None:
    check_review_applies(
        decision,
        seen_evaluated_at=EVALUATED_AT,
        current_evaluated_at=EVALUATED_AT,
        is_stale=False,
    )


def test_the_same_instant_in_another_timezone_is_the_same_evaluation() -> None:
    seen = EVALUATED_AT.astimezone(datetime.now().astimezone().tzinfo)

    check_review_applies(
        ReviewDecision.ACCEPTED,
        seen_evaluated_at=seen,
        current_evaluated_at=EVALUATED_AT,
        is_stale=False,
    )


@pytest.mark.parametrize("decision", list(ReviewDecision))
@pytest.mark.parametrize("offset", [timedelta(microseconds=-1), timedelta(minutes=5)])
def test_a_review_of_another_evaluation_is_refused(
    decision: ReviewDecision, offset: timedelta
) -> None:
    with pytest.raises(DomainError) as refused:
        check_review_applies(
            decision,
            seen_evaluated_at=EVALUATED_AT + offset,
            current_evaluated_at=EVALUATED_AT,
            is_stale=False,
        )

    assert refused.value.error_code == "MATCH_RE_EVALUATED_SINCE_REVIEW"


def test_a_stale_evaluation_cannot_be_accepted() -> None:
    with pytest.raises(DomainError) as refused:
        check_review_applies(
            ReviewDecision.ACCEPTED,
            seen_evaluated_at=EVALUATED_AT,
            current_evaluated_at=EVALUATED_AT,
            is_stale=True,
        )

    assert refused.value.error_code == "MATCH_STALE"


def test_a_stale_evaluation_can_still_be_rejected() -> None:
    # Disagreeing with an out-of-date verdict is safe; only acceptance would put it to use.
    check_review_applies(
        ReviewDecision.REJECTED,
        seen_evaluated_at=EVALUATED_AT,
        current_evaluated_at=EVALUATED_AT,
        is_stale=True,
    )


def test_a_superseded_evaluation_is_reported_before_staleness() -> None:
    # The reviewer must first see the current evaluation; whether it is stale comes after.
    with pytest.raises(DomainError) as refused:
        check_review_applies(
            ReviewDecision.ACCEPTED,
            seen_evaluated_at=EVALUATED_AT - timedelta(minutes=5),
            current_evaluated_at=EVALUATED_AT,
            is_stale=True,
        )

    assert refused.value.error_code == "MATCH_RE_EVALUATED_SINCE_REVIEW"
