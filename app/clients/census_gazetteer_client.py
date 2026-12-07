"""US Census ZCTA Gazetteer client: zip-code centre points for site distance (US-3.2).

Downloads one year's national ZCTA file (a `.zip` holding one text file), and normalizes it into
`ZipCentroidDataset` (`app/schemas/zip_centroid.py`) immediately. The file is validated whole: a
bad archive, header or row rejects all of it, so a refresh never half-replaces good data.

The request carries no data of ours: only the file's public URL.
"""

import asyncio
import io
import logging
import zipfile
from collections.abc import Awaitable, Callable
from datetime import datetime

import httpx
from pydantic import ValidationError

from app.core.clock import utc_now
from app.core.config import get_settings
from app.core.exceptions import ExternalIntegrationError
from app.schemas.zip_centroid import FIRST_GAZETTEER_YEAR, ZipCentroidDataset, ZipCentroidRecord

logger = logging.getLogger(__name__)

SOURCE_NAME = "US Census Gazetteer"
MAX_RETRIES = 3
BACKOFF_BASE_SECONDS = 1.0
RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})
# Census publishes each year's file part-way through that year, so the latest may be last year's.
PROBE_YEARS = 7
# A national file has ~33,800 ZCTAs. Far fewer means a truncated or changed file, which would
# otherwise silently delete most zip codes and push their sites back to city-centre distances.
MIN_ZIP_CENTROID_ROWS = 30_000
# The real file is ~7 MB uncompressed; a much larger entry is not a Gazetteer file.
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
_ZIP_COLUMN, _LATITUDE_COLUMN, _LONGITUDE_COLUMN = "GEOID", "INTPTLAT", "INTPTLONG"


def _invalid(reason: str) -> ExternalIntegrationError:
    return ExternalIntegrationError(
        f"{SOURCE_NAME} returned an unusable ZCTA file ({reason}).",
        error_code="CENSUS_INVALID_RESPONSE",
    )


def _read_single_text_file(content: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = [info for info in archive.infolist() if info.filename.endswith(".txt")]
            if len(entries) != 1:
                raise _invalid(f"expected one text file, found {len(entries)}")
            if entries[0].file_size > MAX_UNCOMPRESSED_BYTES:
                raise _invalid("text file too large")
            return archive.read(entries[0]).decode("utf-8-sig")
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise _invalid("not a readable zip archive") from exc


def parse_zcta_gazetteer(content: bytes, *, min_rows: int) -> list[ZipCentroidRecord]:
    """Every ZCTA's internal point, or `CENSUS_INVALID_RESPONSE` for the whole file.

    Census has used two layouts since 2020: tab-separated with space-padded columns (2020-2024)
    and pipe-separated (2025 on). Columns are found by name, so their order may change too.
    """
    lines = [line for line in _read_single_text_file(content).splitlines() if line.strip()]
    if not lines:
        raise _invalid("empty file")
    delimiter = "|" if "|" in lines[0] else "\t"
    header = [column.strip() for column in lines[0].split(delimiter)]
    try:
        positions = [header.index(c) for c in (_ZIP_COLUMN, _LATITUDE_COLUMN, _LONGITUDE_COLUMN)]
    except ValueError as exc:
        raise _invalid("missing GEOID, INTPTLAT or INTPTLONG column") from exc

    records: dict[str, ZipCentroidRecord] = {}
    for line_number, line in enumerate(lines[1:], start=2):
        fields = [field.strip() for field in line.split(delimiter)]
        try:
            zip_code, latitude, longitude = (fields[position] for position in positions)
            record = ZipCentroidRecord(
                zip_code=zip_code, latitude=float(latitude), longitude=float(longitude)
            )
        except (IndexError, ValueError, ValidationError) as exc:
            raise _invalid(f"malformed row at line {line_number}") from exc
        if record.zip_code in records:
            raise _invalid(f"duplicate zip code at line {line_number}")
        records[record.zip_code] = record

    if len(records) < min_rows:
        raise _invalid(f"only {len(records)} rows, expected at least {min_rows}")
    return list(records.values())


class CensusGazetteerClient:
    """Async Census Gazetteer client with bounded exponential-backoff retries."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        *,
        base_url: str | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], datetime] = utc_now,
        min_rows: int = MIN_ZIP_CENTROID_ROWS,
    ) -> None:
        self._http = http_client
        self._base_url = (base_url or get_settings().CENSUS_GAZETTEER_BASE_URL).rstrip("/")
        self._sleep = sleep_fn
        self._clock = clock
        self._min_rows = min_rows

    def file_url(self, year: int) -> str:
        return f"{self._base_url}/{year}_Gazetteer/{year}_Gaz_zcta_national.zip"

    async def fetch_zip_centroids(self, year: int | None = None) -> ZipCentroidDataset:
        """One year's file, or the latest published one when `year` is None."""
        latest = self._clock().year
        years = (
            [year]
            if year is not None
            else range(latest, max(FIRST_GAZETTEER_YEAR, latest - PROBE_YEARS + 1) - 1, -1)
        )
        for candidate in years:
            url = self.file_url(candidate)
            response = await self._get_with_retry(url)
            if response is None:
                continue  # not published (yet): try the year before
            records = parse_zcta_gazetteer(response.content, min_rows=self._min_rows)
            return ZipCentroidDataset(year=candidate, source_url=url, records=records)
        raise ExternalIntegrationError(
            f"{SOURCE_NAME} has no ZCTA file for {', '.join(str(y) for y in years)}.",
            error_code="CENSUS_REQUEST_REJECTED",
        )

    async def _get_with_retry(self, url: str) -> httpx.Response | None:
        """The response, or None when the file does not exist (404)."""
        attempts = MAX_RETRIES + 1
        for attempt in range(attempts):
            is_last_attempt = attempt == attempts - 1
            try:
                response = await self._http.get(url)
            except httpx.TransportError as exc:  # includes httpx.TimeoutException
                failure = "timeout" if isinstance(exc, httpx.TimeoutException) else "transport"
                if is_last_attempt:
                    raise self._unavailable(attempts, failure) from exc
                await self._backoff(attempt, census_error_type=type(exc).__name__)
                continue

            if response.is_success:
                return response
            if response.status_code == httpx.codes.NOT_FOUND:
                return None
            if response.status_code not in RETRYABLE_STATUS_CODES:
                raise ExternalIntegrationError(
                    f"{SOURCE_NAME} rejected the request (HTTP {response.status_code}).",
                    error_code="CENSUS_REQUEST_REJECTED",
                )
            if is_last_attempt:
                raise self._unavailable(attempts, f"HTTP {response.status_code}")
            await self._backoff(attempt, census_status_code=response.status_code)

        raise AssertionError("unreachable: the retry loop always returns or raises")

    async def _backoff(
        self,
        attempt: int,
        *,
        census_status_code: int | None = None,
        census_error_type: str | None = None,
    ) -> None:
        delay = BACKOFF_BASE_SECONDS * 2**attempt
        logger.warning(
            "census_request.retried",
            extra={
                "census_attempt": attempt + 1,
                "census_delay_seconds": delay,
                "census_status_code": census_status_code,
                "census_error_type": census_error_type,
            },
        )
        await self._sleep(delay)

    @staticmethod
    def _unavailable(attempts: int, failure: str) -> ExternalIntegrationError:
        return ExternalIntegrationError(
            f"{SOURCE_NAME} unavailable after {attempts} attempts ({failure}).",
            error_code="CENSUS_UNAVAILABLE",
        )
