"""FacilityService (US-1.4) against real Postgres; facilities arranged via FacilityRepository."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import FacilityRepository
from app.schemas import FacilityRead, NormalizedFacilityLocation
from app.services import FacilityService


def _site(name: str, city: str, state: str) -> NormalizedFacilityLocation:
    return NormalizedFacilityLocation(
        facility_name=name, city=city, state=state, country="United States"
    )


@pytest.fixture
async def service(db_session: AsyncSession) -> FacilityService:
    repository = FacilityRepository(db_session)
    await repository.upsert_many(
        [
            _site("Alpha Medical Center", "Boston", "Massachusetts"),
            _site("Bravo Hospital", "Austin", "Texas"),
            _site("Charlie Cancer Center", "Boston", "Massachusetts"),
        ]
    )
    await db_session.commit()
    return FacilityService(repository)


async def test_list_facilities_returns_paginated_read_models(service: FacilityService) -> None:
    page = await service.list_facilities(limit=2, offset=0)

    assert (page.total, page.limit, page.offset) == (3, 2, 0)
    assert all(isinstance(item, FacilityRead) for item in page.items)
    assert [item.facility_name for item in page.items] == ["Alpha Medical Center", "Bravo Hospital"]
    assert len(page.items[0].canonical_key) == 64


async def test_list_facilities_applies_case_insensitive_filters(service: FacilityService) -> None:
    page = await service.list_facilities(state="MASSACHUSETTS", city=" boston ")

    assert page.total == 2
    assert [item.facility_name for item in page.items] == [
        "Alpha Medical Center",
        "Charlie Cancer Center",
    ]
