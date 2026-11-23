"""Canonical facility directory endpoint (US-1.4): HTTP transport only."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.core.dependencies import FacilityServiceDep
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.schemas.facility import PaginatedFacilitiesResponse

router = APIRouter(prefix="/facilities", tags=["facilities"])


@router.get("", response_model=PaginatedFacilitiesResponse)
async def list_facilities(
    service: FacilityServiceDep,
    state: Annotated[str | None, Query(max_length=100)] = None,
    city: Annotated[str | None, Query(max_length=100)] = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> PaginatedFacilitiesResponse:
    return await service.list_facilities(state=state, city=city, limit=limit, offset=offset)
