import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.facility import Facility
    from app.models.study import Study


class StudyFacility(Base):
    """Study ↔ Facility association carrying study-specific recruitment details (US-1.3)."""

    __tablename__ = "study_facilities"
    # Unnamed on purpose: Base's naming convention yields uq_study_facilities_study_id_facility_id.
    __table_args__ = (UniqueConstraint("study_id", "facility_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    study_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studies.id", ondelete="CASCADE"), index=True, nullable=False
    )
    facility_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("facilities.id", ondelete="CASCADE"), index=True, nullable=False
    )
    recruitment_status: Mapped[str | None] = mapped_column(String(50), index=True, nullable=True)
    local_contact_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    local_contact_email: Mapped[str | None] = mapped_column(String(200), nullable=True)

    study: Mapped["Study"] = relationship(back_populates="study_facilities")
    facility: Mapped["Facility"] = relationship(back_populates="study_facilities", lazy="joined")
