"""Simulates out-of-band ledger tampering for integrity-verification tests (US-1.6)."""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def tamper_with_snapshot(session: AsyncSession, audit_id: uuid.UUID) -> None:
    """Rewrite a stored snapshot directly in SQL, bypassing the append-only repository."""
    await session.execute(
        text(
            "UPDATE audit_logs SET payload_snapshot = "
            "jsonb_set(payload_snapshot, '{overall_status}', '\"COMPLETED\"') WHERE id = :id"
        ),
        {"id": audit_id},
    )
    await session.commit()
