"""Append-only 21 CFR Part 11 audit ledger (US-1.5).

`AuditLogRepository` deliberately exposes only an append (`log_event()`) and reads
(`list_events()`, `latest_event()`, `get_event()`). There are no update or delete methods, and a
database trigger (migration 0006) rejects UPDATE/DELETE/TRUNCATE issued any other way.

Each entry carries a SHA-256 digest so later tampering is detectable by re-hashing it:
- digest_version 1 (entries written before migration 0006): the snapshot only.
- digest_version 2 (current): the whole entry, i.e. who acted, in which role, on what, the
  action, why, when, and the snapshot, because attribution is what Part 11 audit trails exist
  to protect.
"""

import hashlib
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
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


DIGEST_VERSION_SNAPSHOT_ONLY = 1
DIGEST_VERSION_FULL_ENTRY = 2


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _entry_digest_input(entry: AuditLog) -> dict[str, Any]:
    return {
        "entity_type": entry.entity_type,
        "entity_id": entry.entity_id,
        "action": entry.action,
        "actor_id": entry.actor_id,
        "actor_role": entry.actor_role,
        "reason_for_change": entry.reason_for_change,
        # Normalized to one UTC rendering, so the value read back from Postgres re-hashes equally.
        "recorded_at_utc": entry.recorded_at_utc.astimezone(UTC).isoformat(),
        "payload_snapshot": entry.payload_snapshot,
    }


def expected_digest(entry: AuditLog) -> str | None:
    """The digest `entry` should carry under its own digest_version; None if the version is
    unknown, so verification fails closed rather than trusting an unrecognized scheme."""
    if entry.digest_version == DIGEST_VERSION_SNAPSHOT_ONLY:
        return compute_payload_sha256(entry.payload_snapshot)
    if entry.digest_version == DIGEST_VERSION_FULL_ENTRY:
        return compute_payload_sha256(_entry_digest_input(entry))
    return None


def verify_entry(entry: AuditLog) -> bool:
    """True when re-hashing the stored entry reproduces its recorded digest."""
    return expected_digest(entry) == entry.payload_sha256


def _exact(
    stmt: Select[AuditLog], column: InstrumentedAttribute[str], value: str | None
) -> Select[AuditLog]:
    normalized = (value or "").strip()
    return stmt.where(column == normalized) if normalized else stmt


class AuditLogRepository:
    """Insert-only persistence for `AuditLog` entries; the caller owns the transaction."""

    def __init__(self, session: AsyncSession, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self._session = session
        # Injected so tests can arrange distinct instants without modifying written entries.
        self._clock = clock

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
        recorded_at = self._clock()
        if recorded_at.tzinfo is None:
            raise ValueError("The audit clock must return timezone-aware datetimes.")
        entry = AuditLog(
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            actor_id=actor_id,
            actor_role=actor_role,
            reason_for_change=reason_for_change,
            # Store the canonical (JSON-native) form, not the caller's dict: JSONB cannot hold
            # UUID/datetime, and storing exactly what was hashed keeps the row re-verifiable.
            payload_snapshot=json.loads(canonical_json(payload_snapshot)),
            # Application clock, not Postgres now(): that is the transaction start, so it would
            # predate work done earlier in the request and give every entry of a request one time.
            recorded_at_utc=recorded_at,
            digest_version=DIGEST_VERSION_FULL_ENTRY,
        )
        entry.payload_sha256 = compute_payload_sha256(_entry_digest_input(entry))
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
            # sequence is assigned at insert: it breaks timestamp ties in the order entries were
            # written, and is unique, as paginate() requires.
            AuditLog.recorded_at_utc.desc(),
            AuditLog.sequence.desc(),
            limit=limit,
            offset=offset,
            # Integrity checks must see what Postgres holds now, not identity-map copies cached
            # earlier in this session (which would mask tampering done outside the ORM).
            populate_existing=True,
        )

    async def latest_event(
        self, *, entity_type: str, entity_id: str, action: str
    ) -> AuditLog | None:
        """The most recently written matching entry (by insertion `sequence`), if any."""
        return await self._session.scalar(
            select(AuditLog)
            .where(
                AuditLog.entity_type == entity_type,
                AuditLog.entity_id == entity_id,
                AuditLog.action == action,
            )
            .order_by(AuditLog.sequence.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )

    async def get_event(self, entry_id: uuid.UUID) -> AuditLog | None:
        # populate_existing: callers verify the entry, so it must be what Postgres holds now.
        return await self._session.scalar(
            select(AuditLog)
            .where(AuditLog.id == entry_id)
            .execution_options(populate_existing=True)
        )
