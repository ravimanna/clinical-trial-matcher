import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Identity, SmallInteger, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AuditLog(Base):
    """Insert-only 21 CFR Part 11 ledger entry (US-1.5).

    Rows are never updated or deleted (a trigger enforces it). `payload_sha256` is the
    canonical-JSON digest of the entry under `digest_version`: the snapshot alone (v1), or every
    attribution field plus the snapshot (v2); see `app/repositories/audit_log_repository.py`.
    """

    __tablename__ = "audit_logs"
    # Fetch the database-assigned `sequence` at INSERT ... RETURNING, so reading it after flush
    # never needs a lazy load (illegal under asyncio).
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Insertion order, assigned by Postgres: the unique tie-breaker for entries sharing a time.
    sequence: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), unique=True, nullable=False
    )
    digest_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    action: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(100), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(50), nullable=False)
    reason_for_change: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )
