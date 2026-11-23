"""`/api/v1/facilities` end-to-end via ASGITransport (US-1.4) against real Postgres."""

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import FacilityRepository
from app.schemas import NormalizedFacilityLocation
from evals.helpers import ApiClientFactory, assert_problem


def _site(name: str, city: str, state: str) -> NormalizedFacilityLocation:
    return NormalizedFacilityLocation(
        facility_name=name, city=city, state=state, country="United States"
    )


@pytest.fixture
async def api(
    db_session: AsyncSession, api_client: ApiClientFactory
) -> AsyncIterator[httpx.AsyncClient]:
    await FacilityRepository(db_session).upsert_many(
        [
            _site("Alpha Medical Center", "Boston", "Massachusetts"),
            _site("Bravo Hospital", "Austin", "Texas"),
            _site("Charlie Cancer Center", "Boston", "Massachusetts"),
            _site("Delta Research Institute", "Boston", "Texas"),
        ]
    )
    # Commit arrange data before the request so the request's unit of work cannot undo it.
    await db_session.commit()
    async with api_client() as client:
        yield client


def _names(response: httpx.Response) -> list[str]:
    return [item["facility_name"] for item in response.json()["items"]]


async def test_list_facilities_paginates_in_name_order(api: httpx.AsyncClient) -> None:
    first = await api.get("/api/v1/facilities", params={"limit": 3})
    second = await api.get("/api/v1/facilities", params={"limit": 3, "offset": 3})

    assert first.status_code == 200
    assert {k: first.json()[k] for k in ("total", "limit", "offset")} == {
        "total": 4,
        "limit": 3,
        "offset": 0,
    }
    assert _names(first) == ["Alpha Medical Center", "Bravo Hospital", "Charlie Cancer Center"]
    assert _names(second) == ["Delta Research Institute"]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"state": "massachusetts"}, ["Alpha Medical Center", "Charlie Cancer Center"]),
        (
            {"city": "  BOSTON "},
            ["Alpha Medical Center", "Charlie Cancer Center", "Delta Research Institute"],
        ),
        ({"state": "TEXAS", "city": "boston"}, ["Delta Research Institute"]),
        ({"city": "Nowhere"}, []),
    ],
)
async def test_list_facilities_filters_case_insensitively(
    api: httpx.AsyncClient, params: dict[str, str], expected: list[str]
) -> None:
    response = await api.get("/api/v1/facilities", params=params)

    assert response.status_code == 200
    assert _names(response) == expected
    assert response.json()["total"] == len(expected)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
async def test_list_facilities_rejects_out_of_range_pagination(
    api: httpx.AsyncClient, params: dict[str, int]
) -> None:
    response = await api.get("/api/v1/facilities", params=params)

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
