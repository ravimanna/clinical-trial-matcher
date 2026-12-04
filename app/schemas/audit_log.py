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
    payload_sha256: str = Field(
        description=(
            "SHA-256 of the entry's canonical JSON. Under digest_version 2 it covers every "
            "attribution field and the snapshot; under 1 (older entries) the snapshot only."
        )
    )
    digest_version: int = Field(description="Which fields payload_sha256 covers (1 or 2).")
    recorded_at_utc: datetime
    integrity_verified: bool = Field(
        description="True when re-hashing the stored entry reproduces payload_sha256."
    )


class PaginatedAuditLogsResponse(Page[AuditLogRead]):
    pass
