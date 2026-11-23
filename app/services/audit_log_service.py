"""Audit ledger read use case with live tamper detection (US-1.6)."""

import logging

from app.models.audit_log import AuditLog
from app.repositories.audit_log_repository import AuditLogRepository, compute_payload_sha256
from app.schemas.audit_log import AuditLogRead, PaginatedAuditLogsResponse

logger = logging.getLogger(__name__)


_STORED_FIELDS = tuple(name for name in AuditLogRead.model_fields if name != "integrity_verified")


def _to_read(entry: AuditLog) -> AuditLogRead:
    # Re-hash on every read: a mismatch means the stored snapshot changed after it was recorded.
    verified = compute_payload_sha256(entry.payload_snapshot) == entry.payload_sha256
    stored = {name: getattr(entry, name) for name in _STORED_FIELDS}
    return AuditLogRead.model_validate(stored | {"integrity_verified": verified})


class AuditLogService:
    def __init__(self, audit_log_repository: AuditLogRepository) -> None:
        self._audit = audit_log_repository

    async def list_events(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        action: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> PaginatedAuditLogsResponse:
        entries, total = await self._audit.list_events(
            entity_type=entity_type, entity_id=entity_id, action=action, limit=limit, offset=offset
        )
        items = [_to_read(entry) for entry in entries]
        failed = sum(not item.integrity_verified for item in items)
        log = logger.error if failed else logger.info
        log(
            "audit_logs.listed",
            extra={
                "audit_rows_returned": len(items),
                "audit_rows_total": total,
                "audit_integrity_failures": failed,
            },
        )
        return PaginatedAuditLogsResponse(items=items, total=total, limit=limit, offset=offset)
