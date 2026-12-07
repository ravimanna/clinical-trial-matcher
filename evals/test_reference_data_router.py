"""POST /api/v1/reference-data/zip-centroids/refresh (US-3.2) against scripted Census responses."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import _get_census_gazetteer_client
from app.models import ZipCentroid
from evals.census_fakes import SAMPLE_ROWS, fake_census_client, gazetteer_response
from evals.ctgov_fakes import ScriptedTransport
from evals.helpers import ApiClientFactory, assert_problem, count_rows

REFRESH_URL = "/api/v1/reference-data/zip-centroids/refresh"


async def _refresh(
    api_client: ApiClientFactory, transport: ScriptedTransport, json: dict[str, object]
) -> httpx.Response:
    overrides = {_get_census_gazetteer_client: lambda: fake_census_client(transport)}
    async with api_client(overrides) as api:
        return await api.post(REFRESH_URL, json=json)


async def test_refresh_loads_the_latest_gazetteer_and_is_idempotent(
    api_client: ApiClientFactory, db_session: AsyncSession
) -> None:
    # 2026's file is not out yet in this script; 2025's is.
    transport = ScriptedTransport(httpx.Response(404), gazetteer_response())

    first = await _refresh(api_client, transport, {})
    transport.enqueue(gazetteer_response(layout="tab"))
    again = await _refresh(api_client, transport, {"year": 2025})

    assert first.status_code == 200
    assert first.json() == {
        "source_vintage": "2025 ZCTA Gazetteer",
        "source_url": "https://census.test/gazetteer/2025_Gazetteer/2025_Gaz_zcta_national.zip",
        "loaded": len(SAMPLE_ROWS),
        "inserted": len(SAMPLE_ROWS),
        "updated": 0,
        "removed": 0,
        "unchanged": False,
    }
    # The same data in the older tab layout: nothing to write.
    assert again.json()["unchanged"] is True
    assert await count_rows(db_session, ZipCentroid) == len(SAMPLE_ROWS)


@pytest.mark.parametrize(
    ("failure", "error_code"),
    [
        (httpx.Response(503), "CENSUS_UNAVAILABLE"),
        (httpx.Response(200, content=b"<html>maintenance</html>"), "CENSUS_INVALID_RESPONSE"),
    ],
    ids=["outage", "invalid-file"],
)
async def test_census_outage_is_502_and_keeps_the_loaded_data(
    api_client: ApiClientFactory,
    db_session: AsyncSession,
    failure: httpx.Response,
    error_code: str,
) -> None:
    await _refresh(api_client, ScriptedTransport(gazetteer_response()), {"year": 2026})

    failed = await _refresh(
        api_client, ScriptedTransport(failure, repeat_last=True), {"year": 2026}
    )

    assert_problem(failed, 502, error_code)
    assert await count_rows(db_session, ZipCentroid) == len(SAMPLE_ROWS)


@pytest.mark.parametrize("year", [2019, 2101, "latest"])
async def test_refresh_rejects_out_of_range_year(
    api_client: ApiClientFactory, year: object
) -> None:
    response = await _refresh(api_client, ScriptedTransport(), {"year": year})

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
