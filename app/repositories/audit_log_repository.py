"""Append-only 21 CFR Part 11 audit ledger (US-1.5).

`AuditLogRepository` deliberately exposes only an append (`log_event()`) and a read
(`list_events()`). There are no update or delete methods: ledger entries are immutable once
written, and each one carries a SHA-256 digest of its canonical JSON snapshot so any later
tampering with the stored payload is detectable by re-hashing it.
"""

import hashlib
import json
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.models.audit_log import AuditLog
from app.repositories.pagination import paginate


def canonical_json(payload: dict[str, Any]) -> str:
    """Byte-stable JSON form of `payload`, the exact input to the ledger digest."""
    # sort_keys + compact separators make the output independent of dict insertion order and
    # whitespace; default=str renders UUID/datetime/Decimal deterministically, so the same
    # logical payload always hashes to the same digest.
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def compute_payload_sha256(payload: dict[str, Any]) -> str:
    """Lowercase 64-char hex SHA-256 of the canonical JSON of `payload`."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _exact(
    stmt: Select[AuditLog], column: InstrumentedAttribute[str], value: str | None
) -> Select[AuditLog]:
    normalized = (value or "").strip()
    return stmt.where(column == normalized) if normalized else stmt


class AuditLogRepository:
    """Insert-only persistence for `AuditLog` entries; the caller owns the transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def log_event(
        self,
        *,
        entity_type: str,
        entity_id: str,
        action: str,
        actor_id: str,
        actor_role: str,
        payload_snapshot: dict[str, Any],
        reason_for_change: str | None = None,
    ) -> AuditLog:
        canonical = canonical_json(payload_snapshot)
        entry = AuditLog(
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            actor_id=actor_id,
            actor_role=actor_role,
            reason_for_change=reason_for_change,
            # Store the canonical (JSON-native) form, not the caller's dict: JSONB cannot hold
            # UUID/datetime, and storing exactly what was hashed keeps the row re-verifiable.
            payload_snapshot=json.loads(canonical),
            payload_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )
        self._session.add(entry)
        # flush, never commit: the audit row must share the caller's unit of work so it is
        # committed or rolled back atomically with the change it records.
        await self._session.flush()
        return entry

    async def list_events(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        action: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[AuditLog], int]:
        stmt = select(AuditLog)
        stmt = _exact(stmt, AuditLog.entity_type, entity_type)
        stmt = _exact(stmt, AuditLog.entity_id, entity_id)
        stmt = _exact(stmt, AuditLog.action, action)

        return await paginate(
            self._session,
            stmt,
            # recorded_at_utc is Postgres now() (transaction start), so one batch shares a
            # timestamp; id DESC makes ordering deterministic within it.
            AuditLog.recorded_at_utc.desc(),
            AuditLog.id.desc(),
            limit=limit,
            offset=offset,
            # Integrity checks must see what Postgres holds now, not identity-map copies cached
            # earlier in this session (which would mask tampering done outside the ORM).
            populate_existing=True,
        )
