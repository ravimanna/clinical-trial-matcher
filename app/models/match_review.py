import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class MatchReview(Base):
    """A clinician's sign-off on one evaluation of a match (US-4.2): append-only.

    Rows are never updated or deleted (a trigger enforces it, migration 0013). A later review
    supersedes an earlier one; the match's review status is derived on read from its latest
    review of the current evaluation, and the match itself is never edited by a review.
    """

    __tablename__ = "match_reviews"
    # Fetch the database-assigned `sequence` at INSERT ... RETURNING, so reading it after flush
    # never needs a lazy load (illegal under asyncio).
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Insertion order, assigned by Postgres: decides "latest" and breaks reviewed_at ties.
    sequence: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), unique=True, nullable=False
    )
    trial_match_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trial_matches.id"), index=True, nullable=False
    )
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    reviewer_id: Mapped[str] = mapped_column(String(100), nullable=False)
    reviewer_role: Mapped[str] = mapped_column(String(50), nullable=False)
    # The evaluation reviewed: the match's evaluated_at when the review was written, and that
    # evaluation's MATCH_EVALUATED audit entry (NULL if it could not be matched).
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    evaluated_audit_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("audit_logs.id"), nullable=True
    )
    # Application clock: Postgres now() is the transaction start (CLAUDE.md, timestamps).
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
