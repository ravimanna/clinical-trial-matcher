"""Facility directory API contracts (US-1.4)."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.schemas.pagination import Page


class FacilityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    canonical_key: str
    facility_name: str
    city: str | None
    state: str | None
    zip_code: str | None
    country: str | None
    latitude: float | None
    longitude: float | None
    created_at: datetime


class PaginatedFacilitiesResponse(Page[FacilityRead]):
    pass
