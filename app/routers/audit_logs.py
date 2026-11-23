"""Read-only audit ledger endpoint with live integrity verification (US-1.6)."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.core.dependencies import AuditLogServiceDep
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.schemas.audit_log import PaginatedAuditLogsResponse

router = APIRouter(prefix="/audit-logs", tags=["audit-logs"])


# Filter lengths mirror the audit_logs columns, so oversized input is a 422 rather than a scan.
@router.get("", response_model=PaginatedAuditLogsResponse)
async def list_audit_logs(
    service: AuditLogServiceDep,
    entity_type: Annotated[str | None, Query(max_length=50)] = None,
    entity_id: Annotated[str | None, Query(max_length=100)] = None,
    action: Annotated[str | None, Query(max_length=100)] = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> PaginatedAuditLogsResponse:
    return await service.list_events(
        entity_type=entity_type, entity_id=entity_id, action=action, limit=limit, offset=offset
    )
