"""Offline US Census Gazetteer fakes shared by the client, repository, service and router evals.

`gazetteer_archive` builds a real `.zip` in memory in either published layout, so parsing is
exercised end to end without the network. Coordinates are real public zip-code centres.
"""

import io
import zipfile
from datetime import UTC, datetime
from typing import Literal

import httpx

from app.clients import CensusGazetteerClient
from evals.ctgov_fakes import ScriptedTransport, SleepSpy

TEST_CENSUS_URL = "https://census.test/gazetteer"
TODAY = datetime(2026, 12, 7, tzinfo=UTC)

# (zip, INTPTLAT, INTPTLONG) from the Census file. 02215 is Dana-Farber's zip code.
BOSTON_FENWAY = ("02215", 42.347635, -71.103082)
CAMBRIDGE_HARVARD = ("02138", 42.379540, -71.132430)
PHILADELPHIA_UNIVERSITY_CITY = ("19104", 39.958518, -75.199115)
SAMPLE_ROWS = [BOSTON_FENWAY, CAMBRIDGE_HARVARD, PHILADELPHIA_UNIVERSITY_CITY]

Layout = Literal["pipe", "tab"]
_PIPE_HEADER = "GEOID|GEOIDFQ|ALAND|AWATER|ALAND_SQMI|AWATER_SQMI|INTPTLAT|INTPTLONG"
_TAB_HEADER = "GEOID\tALAND\tALAND_SQMI\tAWATER\tAWATER_SQMI\tINTPTLAT\tINTPTLONG" + " " * 20


def _line(row: tuple[str, float, float], layout: Layout) -> str:
    zip_code, latitude, longitude = row
    if layout == "pipe":
        return f"{zip_code}|860Z200US{zip_code}|1|0|0.1|0|{latitude}|{longitude}"
    # 2020-2024 files pad the last column with spaces.
    return f"{zip_code}\t1\t0.1\t0\t0\t{latitude}\t{longitude}" + " " * 20


def gazetteer_text(rows: list[tuple[str, float, float]], layout: Layout = "pipe") -> str:
    header = _PIPE_HEADER if layout == "pipe" else _TAB_HEADER
    return "\n".join([header, *(_line(row, layout) for row in rows)]) + "\n"


def gazetteer_archive(
    rows: list[tuple[str, float, float]] = SAMPLE_ROWS,
    *,
    layout: Layout = "pipe",
    text: str | None = None,
    year: int = 2026,
) -> bytes:
    """A Gazetteer `.zip` holding one text file: `rows` in `layout`, or `text` verbatim."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            f"{year}_Gaz_zcta_national.txt",
            text if text is not None else gazetteer_text(rows, layout),
        )
    return buffer.getvalue()


def gazetteer_response(
    rows: list[tuple[str, float, float]] = SAMPLE_ROWS, *, layout: Layout = "pipe"
) -> httpx.Response:
    return httpx.Response(200, content=gazetteer_archive(rows, layout=layout))


def fake_census_client(
    transport: ScriptedTransport,
    sleep_spy: SleepSpy | None = None,
    *,
    today: datetime = TODAY,
    min_rows: int = 1,
) -> CensusGazetteerClient:
    """A real CensusGazetteerClient whose HTTP layer is the scripted transport.

    `min_rows` defaults to 1 so small fixture files pass; the production floor is tested on its
    own.
    """
    return CensusGazetteerClient(
        httpx.AsyncClient(transport=transport.as_mock()),
        base_url=TEST_CENSUS_URL,
        sleep_fn=sleep_spy or SleepSpy(),
        clock=lambda: today,
        min_rows=min_rows,
    )
