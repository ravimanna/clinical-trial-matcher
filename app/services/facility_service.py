"""Facility directory use cases (US-1.4)."""

from app.repositories.facility_repository import FacilityRepository
from app.schemas.facility import FacilityRead, PaginatedFacilitiesResponse


class FacilityService:
    def __init__(self, facility_repository: FacilityRepository) -> None:
        self._facilities = facility_repository

    async def list_facilities(
        self,
        *,
        state: str | None = None,
        city: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> PaginatedFacilitiesResponse:
        items, total = await self._facilities.list_facilities(
            state=state, city=city, limit=limit, offset=offset
        )
        return PaginatedFacilitiesResponse(
            items=[FacilityRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )
