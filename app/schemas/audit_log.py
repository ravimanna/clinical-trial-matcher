"""Audit ledger read contracts (US-1.6)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.pagination import Page


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entity_type: str
    entity_id: str
    action: str
    actor_id: str
    actor_role: str
    reason_for_change: str | None
    payload_snapshot: dict[str, Any]
    payload_sha256: str
    recorded_at_utc: datetime
    integrity_verified: bool = Field(
        description="True when re-hashing the stored snapshot reproduces payload_sha256."
    )


class PaginatedAuditLogsResponse(Page[AuditLogRead]):
    pass
