"""Clinician sign-off rules (US-4.2): who may review, and which evaluation a review may apply to.

Pure rules, kept in `domain/` so the guardrail proves they touch no database, network or model.
"""

from datetime import datetime

from app.core.exceptions import DomainError, PermissionDeniedError
from app.schemas.match_review import ReviewDecision

# Only clinicians sign off an AI recommendation (US-4.2 decision 2). Exact role names: the role
# is still a header until real authentication replaces it, so nothing is normalized into one.
CLINICAL_REVIEWER_ROLES = frozenset({"PHYSICIAN", "COORDINATOR"})


def check_reviewer_role(role: str) -> None:
    if role not in CLINICAL_REVIEWER_ROLES:
        raise PermissionDeniedError(
            "Only a physician or coordinator may review an AI recommendation.",
            "REVIEWER_ROLE_NOT_PERMITTED",
        )


def check_review_applies(
    decision: ReviewDecision,
    *,
    seen_evaluated_at: datetime,
    current_evaluated_at: datetime,
    is_stale: bool,
) -> None:
    """Refuse a review of anything but the current evaluation, and acceptance of a stale one.

    A review signs off the verdict the reviewer read; if the match was re-evaluated after they
    opened it, they have not read the verdict it now holds. A stale verdict (chart or trial
    changed since) may still be rejected, but accepting it would put an out-of-date judgement
    to use.
    """
    if seen_evaluated_at != current_evaluated_at:
        raise DomainError(
            "This result was re-evaluated after it was opened; review the current evaluation.",
            "MATCH_RE_EVALUATED_SINCE_REVIEW",
        )
    if is_stale and decision is ReviewDecision.ACCEPTED:
        raise DomainError(
            "This result is stale: the chart or trial changed since it was evaluated. "
            "Re-evaluate it before accepting.",
            "MATCH_STALE",
        )
