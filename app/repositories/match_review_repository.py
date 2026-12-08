"""Append-only persistence of clinician reviews (US-4.2).

`MatchReviewRepository` exposes only an append (`add_review()`) and a read (`list_reviews()`); a
database trigger (migration 0013) rejects UPDATE/DELETE/TRUNCATE issued any other way. A later
review supersedes an earlier one, so nothing is ever edited.
"""

import uuid
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.core.clock import utc_now
from app.models.match_review import MatchReview
from app.models.trial_match import TrialMatch
from app.repositories.pagination import paginate
from app.schemas.match_review import MatchReviewInput


class MatchReviewRepository:
    """Insert-only persistence for `MatchReview` rows; the caller owns the transaction."""

    def __init__(self, session: AsyncSession, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._session = session
        # Injected so tests can order reviews deterministically instead of sleeping.
        self._clock = clock

    async def add_review(self, data: MatchReviewInput) -> MatchReview:
        review = MatchReview(**data.model_dump(), reviewed_at=self._clock())
        self._session.add(review)
        # flush, never commit: the review shares the caller's unit of work with its audit entry.
        await self._session.flush()
        # The reviewed match may already be in this session's identity map, holding the latest
        # review it loaded earlier; eager loads never overwrite a loaded attribute, so a later
        # read in the same session would show the superseded review without this.
        match = self._session.identity_map.get(
            self._session.identity_key(TrialMatch, data.trial_match_id)
        )
        if isinstance(match, TrialMatch):
            set_committed_value(match, "latest_review", review)
        return review

    async def list_reviews(
        self, trial_match_id: uuid.UUID, *, limit: int = 20, offset: int = 0
    ) -> tuple[list[MatchReview], int]:
        """One match's reviews, newest first (insertion order; `sequence` is unique)."""
        return await paginate(
            self._session,
            select(MatchReview).where(MatchReview.trial_match_id == trial_match_id),
            MatchReview.sequence.desc(),
            limit=limit,
            offset=offset,
        )
