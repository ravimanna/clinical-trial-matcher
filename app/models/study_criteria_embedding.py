import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.embeddings import CRITERIA_EMBEDDING_DIMENSIONS


class StudyCriteriaEmbedding(Base):
    """A study's searchable representation for candidate-trial ranking (US-3.1).

    Derived, rebuildable retrieval state, kept apart from `studies` on purpose: writing it never
    touches the audited trial record or its `last_synced_at` (which drives match staleness), and
    loading a study never drags a 1536-float vector along. `source_sha256` and `embedding_model`
    record what the vector was computed from, so only changed trials are re-embedded.
    """

    __tablename__ = "study_criteria_embeddings"

    study_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studies.id", ondelete="CASCADE"), primary_key=True
    )
    embedding: Mapped[list[float]] = mapped_column(
        Vector(CRITERIA_EMBEDDING_DIMENSIONS), nullable=False
    )
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)
    embedded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
