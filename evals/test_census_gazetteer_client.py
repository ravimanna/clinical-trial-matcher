"""CensusGazetteerClient (US-3.2) against scripted Census responses. No live network."""

import httpx
import pytest

from app.clients.census_gazetteer_client import MIN_ZIP_CENTROID_ROWS, parse_zcta_gazetteer
from app.core.exceptions import ExternalIntegrationError
from app.schemas.zip_centroid import ZipCentroidRecord
from evals.census_fakes import (
    BOSTON_FENWAY,
    SAMPLE_ROWS,
    TEST_CENSUS_URL,
    Layout,
    fake_census_client,
    gazetteer_archive,
    gazetteer_response,
    gazetteer_text,
)
from evals.ctgov_fakes import ScriptedTransport, SleepSpy


def _url(year: int) -> str:
    return f"{TEST_CENSUS_URL}/{year}_Gazetteer/{year}_Gaz_zcta_national.zip"


async def test_latest_year_is_found_by_probing_downward() -> None:
    # Today is 2026-12-07: neither this year's nor last year's file is out in this script.
    transport = ScriptedTransport(httpx.Response(404), httpx.Response(404), gazetteer_response())

    dataset = await fake_census_client(transport).fetch_zip_centroids()

    assert [str(r.url) for r in transport.requests] == [_url(2026), _url(2025), _url(2024)]
    assert (dataset.year, dataset.source_url, dataset.source_vintage) == (
        2024,
        _url(2024),
        "2024 ZCTA Gazetteer",
    )
    assert len(dataset.records) == len(SAMPLE_ROWS)


async def test_pinned_year_is_fetched_directly() -> None:
    transport = ScriptedTransport(gazetteer_response())

    dataset = await fake_census_client(transport).fetch_zip_centroids(2023)

    assert [str(r.url) for r in transport.requests] == [_url(2023)]
    assert dataset.year == 2023


async def test_no_published_file_in_the_probe_window_is_rejected() -> None:
    transport = ScriptedTransport(httpx.Response(404), repeat_last=True)

    with pytest.raises(ExternalIntegrationError) as excinfo:
        await fake_census_client(transport).fetch_zip_centroids()

    assert excinfo.value.error_code == "CENSUS_REQUEST_REJECTED"
    # 2026 back to 2020: ZCTA files before 2020 use other boundaries and are never probed.
    assert [str(r.url) for r in transport.requests] == [_url(y) for y in range(2026, 2019, -1)]


@pytest.mark.parametrize("layout", ["pipe", "tab"])
def test_gazetteer_rows_parse_to_zip_centres(layout: Layout) -> None:
    records = parse_zcta_gazetteer(gazetteer_archive(layout=layout), min_rows=1)

    assert records[0] == ZipCentroidRecord(
        zip_code=BOSTON_FENWAY[0], latitude=BOSTON_FENWAY[1], longitude=BOSTON_FENWAY[2]
    )
    assert [r.zip_code for r in records] == [row[0] for row in SAMPLE_ROWS]


@pytest.mark.parametrize(
    "archive",
    [
        b"not a zip archive",
        gazetteer_archive(text="ZIP|LAT|LON\n02215|42.3|-71.1\n"),
        gazetteer_archive(text=gazetteer_text(SAMPLE_ROWS) + "02215|x|1|0|0|0|not-a-number|-71\n"),
        gazetteer_archive(text=gazetteer_text(SAMPLE_ROWS) + "2215|x|1|0|0|0|42.3|-71.1\n"),
        gazetteer_archive(text=gazetteer_text(SAMPLE_ROWS) + "02199|x|1|0|0|0|91.0|-71.1\n"),
        gazetteer_archive(text=gazetteer_text(SAMPLE_ROWS) + "02199|x|1\n"),
        gazetteer_archive([*SAMPLE_ROWS, BOSTON_FENWAY]),
        gazetteer_archive(text=""),
    ],
    ids=[
        "not-zip",
        "wrong-header",
        "bad-coordinate",
        "four-digit-zip",
        "out-of-range",
        "short-row",
        "duplicate-zip",
        "empty",
    ],
)
def test_malformed_or_truncated_gazetteer_is_rejected_whole(archive: bytes) -> None:
    with pytest.raises(ExternalIntegrationError) as excinfo:
        parse_zcta_gazetteer(archive, min_rows=1)

    assert excinfo.value.error_code == "CENSUS_INVALID_RESPONSE"


def test_a_file_below_the_row_floor_is_rejected() -> None:
    # The production floor: a national file has ~33,800 zip codes, so 3 means truncation.
    with pytest.raises(ExternalIntegrationError, match="only 3 rows") as excinfo:
        parse_zcta_gazetteer(gazetteer_archive(), min_rows=MIN_ZIP_CENTROID_ROWS)

    assert excinfo.value.error_code == "CENSUS_INVALID_RESPONSE"


@pytest.mark.parametrize(
    ("steps", "error_code", "retries"),
    [
        ([httpx.Response(503)], "CENSUS_UNAVAILABLE", 3),
        ([httpx.ReadTimeout("read timed out")], "CENSUS_UNAVAILABLE", 3),
        ([httpx.Response(403, text="upstream detail")], "CENSUS_REQUEST_REJECTED", 0),
        ([httpx.Response(200, content=b"<html>maintenance</html>")], "CENSUS_INVALID_RESPONSE", 0),
    ],
    ids=["503", "timeout", "403", "html-instead-of-zip"],
)
async def test_upstream_failures_map_to_census_error_codes(
    steps: list[httpx.Response | Exception], error_code: str, retries: int
) -> None:
    sleep_spy = SleepSpy()
    transport = ScriptedTransport(*steps, repeat_last=True)

    with pytest.raises(ExternalIntegrationError) as excinfo:
        await fake_census_client(transport, sleep_spy).fetch_zip_centroids(2026)

    assert excinfo.value.error_code == error_code
    assert excinfo.value.message.startswith("US Census Gazetteer")
    assert "upstream detail" not in excinfo.value.message
    assert sleep_spy.delays == [1.0, 2.0, 4.0][:retries]


async def test_a_transient_failure_is_retried_then_succeeds() -> None:
    sleep_spy = SleepSpy()
    transport = ScriptedTransport(httpx.Response(503), gazetteer_response())

    dataset = await fake_census_client(transport, sleep_spy).fetch_zip_centroids(2026)

    assert len(dataset.records) == len(SAMPLE_ROWS)
    assert sleep_spy.delays == [1.0]
