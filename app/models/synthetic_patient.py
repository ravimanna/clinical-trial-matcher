import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def _utcnow() -> datetime:
    # Application clock, not server_default=now(): Postgres now() is the transaction start time,
    # so every patient in one seed batch would otherwise share an identical timestamp.
    return datetime.now(UTC)


class SyntheticPatient(Base):
    """A zero-PHI, FHIR-aligned synthetic patient profile, upserted by `patient_id` (US-2.1)."""

    __tablename__ = "synthetic_patients"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Natural key `SYNTH-PT-*`; the prefix makes synthetic records unmistakable for real MRNs.
    patient_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    age_years: Mapped[int | None] = mapped_column(nullable=True)
    sex: Mapped[str | None] = mapped_column(String(16), nullable=True)
    conditions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, nullable=False)
    biomarkers: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, nullable=False)
    lab_results: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, nullable=False)
    medications: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    ecog_performance_status: Mapped[int | None] = mapped_column(nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    state: Mapped[str | None] = mapped_column(String(50), nullable=True)
    zip_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    latitude: Mapped[float | None] = mapped_column(nullable=True)
    longitude: Mapped[float | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
