"""Clinician sign-off on AI recommendations (US-4.2).

A review is an append-only record that arrives after the evaluation: no paused workflow, and no
change to the match (decision D-10, US-4.2 decision 1). Reviewing checks the reviewer's role,
locks the match, checks the review applies to the evaluation the reviewer saw (and that an
acceptance is not of a stale one), then writes the review and its `MATCH_REVIEWED` audit entry
in the caller's transaction, so both are saved or neither is.
"""

import logging
import uuid
from datetime import datetime

from app.core.audit_events import (
    AUDIT_ACTION_MATCH_EVALUATED,
    AUDIT_ACTION_MATCH_REVIEWED,
    AUDIT_ENTITY_TRIAL_MATCH,
)
from app.core.exceptions import ResourceNotFoundError
from app.domain.review_policy import check_review_applies, check_reviewer_role
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.match_review_repository import MatchReviewRepository
from app.repositories.trial_match_repository import TrialMatchRepository
from app.schemas.actor_context import ActorContext
from app.schemas.eligibility import TrialMatchSummaryRead
from app.schemas.match_review import (
    MatchReviewAuditSnapshot,
    MatchReviewCreate,
    MatchReviewInput,
    MatchReviewRead,
    PaginatedMatchReviewsResponse,
)

logger = logging.getLogger(__name__)


class MatchReviewService:
    def __init__(
        self,
        match_review_repository: MatchReviewRepository,
        trial_match_repository: TrialMatchRepository,
        audit_log_repository: AuditLogRepository,
    ) -> None:
        self._reviews = match_review_repository
        self._matches = trial_match_repository
        self._audit = audit_log_repository

    async def review_match(
        self, match_id: uuid.UUID, request: MatchReviewCreate, actor: ActorContext
    ) -> MatchReviewRead:
        # The role is a property of the request: refuse before revealing whether the match exists.
        check_reviewer_role(actor.actor_role)
        stored = await self._matches.get_for_review(match_id)
        if stored is None:
            raise ResourceNotFoundError(f"Trial match {match_id} not found.")
        match = TrialMatchSummaryRead.model_validate(stored)
        check_review_applies(
            request.decision,
            seen_evaluated_at=request.evaluated_at,
            current_evaluated_at=match.evaluated_at,
            is_stale=match.is_stale,
        )

        entity_id = f"{match.patient_id}:{match.nct_id}"
        evaluated_entry_id = await self._evaluation_entry_id(entity_id, match.evaluated_at)
        review = MatchReviewRead.model_validate(
            await self._reviews.add_review(
                MatchReviewInput(
                    trial_match_id=match.id,
                    decision=request.decision,
                    reason=request.reason,
                    reviewer_id=actor.actor_id,
                    reviewer_role=actor.actor_role,
                    evaluated_at=match.evaluated_at,
                    evaluated_audit_entry_id=evaluated_entry_id,
                )
            )
        )
        await self._audit.log_event(
            entity_type=AUDIT_ENTITY_TRIAL_MATCH,
            entity_id=entity_id,
            action=AUDIT_ACTION_MATCH_REVIEWED,
            actor_id=actor.actor_id,
            actor_role=actor.actor_role,
            reason_for_change=review.reason,
            payload_snapshot=MatchReviewAuditSnapshot(
                review=review,
                patient_id=match.patient_id,
                nct_id=match.nct_id,
                ai_overall_status=match.overall_status.value,
                evaluated_audit_entry_id=evaluated_entry_id,
            ).model_dump(mode="json"),
        )
        logger.info(
            "match_review.recorded",
            extra={
                "nct_id": match.nct_id,
                "patient_id": match.patient_id,
                "match_review_id": str(review.id),
                "match_review_decision": review.decision.value,
                "match_review_evaluation_referenced": evaluated_entry_id is not None,
            },
        )
        return review

    async def list_reviews(
        self, match_id: uuid.UUID, *, limit: int = 20, offset: int = 0
    ) -> PaginatedMatchReviewsResponse:
        if not await self._matches.exists(match_id):
            raise ResourceNotFoundError(f"Trial match {match_id} not found.")
        reviews, total = await self._reviews.list_reviews(match_id, limit=limit, offset=offset)
        return PaginatedMatchReviewsResponse(
            items=[MatchReviewRead.model_validate(review) for review in reviews],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def _evaluation_entry_id(
        self, entity_id: str, evaluated_at: datetime
    ) -> uuid.UUID | None:
        """The MATCH_EVALUATED entry of the evaluation reviewed, or None if it cannot be matched.

        The match row is locked, so its latest entry is that evaluation's unless the ledger and
        the row disagree (an evaluation stored before audit references existed).
        """
        entry = await self._audit.latest_event(
            entity_type=AUDIT_ENTITY_TRIAL_MATCH,
            entity_id=entity_id,
            action=AUDIT_ACTION_MATCH_EVALUATED,
        )
        if entry is None:
            return None
        try:
            recorded = datetime.fromisoformat(str(entry.payload_snapshot.get("evaluated_at")))
        except ValueError:
            return None
        return entry.id if recorded == evaluated_at else None
