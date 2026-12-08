import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    DateTime,
    Double,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    and_,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, aliased, mapped_column, relationship

from app.core.clock import utc_now
from app.core.database import Base
from app.models.match_review import MatchReview

if TYPE_CHECKING:
    from app.models.study import Study
    from app.models.synthetic_patient import SyntheticPatient

# Each match's reviews ranked newest first. "Latest review" is a row-limited relationship over
# this window (SQLAlchemy's documented pattern), so it eager-loads in one query per page.
_ranked_reviews = select(
    MatchReview,
    func.row_number()
    .over(partition_by=MatchReview.trial_match_id, order_by=MatchReview.sequence.desc())
    .label("review_rank"),
).subquery()
_LatestReview = aliased(MatchReview, _ranked_reviews)


class TrialMatch(Base):
    """The latest eligibility evaluation of one (patient, study) pair, upserted (US-2.4).

    Re-evaluating overwrites this row; the full history of every evaluation lives in the
    append-only `audit_logs` ledger (`MATCH_EVALUATED`).
    """

    __tablename__ = "trial_matches"
    # Auto-named uq_trial_matches_synthetic_patient_id_study_id by the Base naming convention;
    # its leading column also serves lookups by patient, so no separate index is needed.
    __table_args__ = (UniqueConstraint("synthetic_patient_id", "study_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Named synthetic_patient_id (not patient_id) because `patient_id` everywhere else means the
    # natural SYNTH-PT-* key, which is what the API exposes.
    synthetic_patient_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("synthetic_patients.id", ondelete="CASCADE"), nullable=False
    )
    study_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studies.id", ondelete="CASCADE"), index=True, nullable=False
    )
    prefilter_passed: Mapped[bool] = mapped_column(nullable=False)
    prefilter_exclusion_reasons: Mapped[list[str]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    overall_status: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    # The model's own, uncalibrated confidence; NULL when no model produced the verdict.
    model_reported_confidence: Mapped[float | None] = mapped_column(Double, nullable=True)
    summary_rationale: Mapped[str] = mapped_column(Text, nullable=False)
    clause_evaluations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    missing_information_flags: Mapped[list[str]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    # NULL when the verdict came from the deterministic pre-filter alone (no LLM call).
    llm_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Frozen record of what the model was asked (US-2.3 coverage): the numbered criteria, or the
    # raw text when it could not be numbered, plus a digest of the trial's criteria text at
    # evaluation time. Re-ingestion overwrites studies.eligibility_criteria_raw, so without
    # these a stored clause's "I6" could not be traced to the requirement it answered.
    evaluated_criteria: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    evaluated_criteria_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    evaluated_criteria_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The patient chart and trial version this evaluation used, by reference rather than copy:
    # the PATIENT_SEEDED / STUDY_INGESTED audit entries holding those versions (append-only, so
    # they cannot disappear) and digests of the exact data used. synthetic_patients and studies
    # hold only the current version, which each re-seed / re-ingest overwrites. Recorded for
    # every evaluation, hard-rule-only included; NULL when the version could not be matched.
    evaluated_patient_audit_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("audit_logs.id"), nullable=True
    )
    evaluated_patient_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evaluated_study_audit_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("audit_logs.id"), nullable=True
    )
    evaluated_study_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The reasoning contract the model answered under (US-2.3); NULL when no model ran, and for
    # matches from before 0012, when the model chose each clause's status itself.
    reasoning_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    force_llm: Mapped[bool] = mapped_column(default=False, nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    # lazy="raise": every query must name its loads, so an accidental N+1 fails fast.
    synthetic_patient: Mapped["SyntheticPatient"] = relationship(lazy="raise")
    study: Mapped["Study"] = relationship(lazy="raise")
    # The latest review, whichever evaluation it signed (US-4.2); whether it applies to the
    # current one is decided on read. Read-only: reviews are written through MatchReview.
    latest_review: Mapped[MatchReview | None] = relationship(
        _LatestReview,
        primaryjoin=lambda: and_(
            _LatestReview.trial_match_id == TrialMatch.id, _ranked_reviews.c.review_rank == 1
        ),
        uselist=False,
        viewonly=True,
        lazy="raise",
    )
