"""Simulates out-of-band ledger tampering for integrity-verification tests (US-1.5/US-1.6).

The append-only trigger (migration 0006) blocks UPDATE, so tampering here does what a privileged
attacker would: disable the trigger, rewrite the row in SQL, re-enable it. All of it happens in
the per-test transaction, which is rolled back.
"""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

APPEND_ONLY_TRIGGER = "trg_audit_logs_append_only"

# Column → SQL expression that alters it. Each one changes a field the digest must cover.
TAMPERINGS: dict[str, str] = {
    "payload_snapshot": ("jsonb_set(payload_snapshot, '{overall_status}', '\"COMPLETED\"', true)"),
    "actor_id": "'someone-else'",
    "actor_role": "'ADMIN'",
    "action": "'STUDY_WITHDRAWN'",
    "entity_type": "'Patient'",
    "entity_id": "'NCT09999999'",
    "reason_for_change": "'Backdated correction'",
    "recorded_at_utc": "recorded_at_utc - interval '1 day'",
}


async def tamper_with_entry(session: AsyncSession, audit_id: uuid.UUID, column: str) -> None:
    """Rewrite one column of a stored entry directly in SQL, bypassing the repository."""
    expression = TAMPERINGS[column]
    await session.execute(text(f"ALTER TABLE audit_logs DISABLE TRIGGER {APPEND_ONLY_TRIGGER}"))
    await session.execute(
        text(f"UPDATE audit_logs SET {column} = {expression} WHERE id = :id"), {"id": audit_id}
    )
    await session.execute(text(f"ALTER TABLE audit_logs ENABLE TRIGGER {APPEND_ONLY_TRIGGER}"))
    await session.commit()


async def tamper_with_snapshot(session: AsyncSession, audit_id: uuid.UUID) -> None:
    await tamper_with_entry(session, audit_id, "payload_snapshot")
