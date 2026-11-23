import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.study_facility import StudyFacility

# Fixed by the column type: changing it requires a migration and re-embedding every study.
CRITERIA_EMBEDDING_DIMENSIONS = 1536


class Study(Base):
    """A ClinicalTrials.gov study, upserted idempotently by its NCT ID (US-1.2)."""

    __tablename__ = "studies"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    nct_id: Mapped[str] = mapped_column(String(20), unique=True, index=True, nullable=False)
    brief_title: Mapped[str] = mapped_column(Text, nullable=False)
    official_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    overall_status: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    phase: Mapped[str | None] = mapped_column(String(50), nullable=True)
    conditions: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    interventions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, nullable=False)
    eligibility_criteria_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Populated in Phase 2; NULL rows fall back to recency ordering in hybrid retrieval.
    criteria_embedding: Mapped[list[float] | None] = mapped_column(
        Vector(CRITERIA_EMBEDDING_DIMENSIONS), nullable=True
    )
    sex: Mapped[str] = mapped_column(String(20), default="ALL", nullable=False)
    min_age_years: Mapped[int | None] = mapped_column(nullable=True)
    max_age_years: Mapped[int | None] = mapped_column(nullable=True)
    healthy_volunteers: Mapped[bool] = mapped_column(default=False, nullable=False)
    last_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    study_facilities: Mapped[list["StudyFacility"]] = relationship(
        back_populates="study", cascade="all, delete-orphan", lazy="selectin"
    )
