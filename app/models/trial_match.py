import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, Double, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.study import Study
    from app.models.synthetic_patient import SyntheticPatient


def _utcnow() -> datetime:
    # Application clock, not server_default=now(): Postgres now() is the transaction start time,
    # so a re-evaluation would otherwise be indistinguishable from the original in one batch.
    return datetime.now(UTC)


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
    force_llm: Mapped[bool] = mapped_column(default=False, nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    # lazy="raise": every query must name its loads, so an accidental N+1 fails fast.
    synthetic_patient: Mapped["SyntheticPatient"] = relationship(lazy="raise")
    study: Mapped["Study"] = relationship(lazy="raise")
