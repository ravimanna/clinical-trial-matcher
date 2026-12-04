"""ClinicalTrials.gov v2 `/studies` client (US-1.1).

Upstream JSON is parsed into private DTOs mirroring the v2 `protocolSection` modules, then
normalized immediately into the internal transfer records `NormalizedStudy` /
`NormalizedFacilityLocation` (`app/schemas/ingestion.py`). Nothing outside this module sees the
upstream shape.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import get_settings
from app.core.exceptions import ExternalIntegrationError
from app.schemas.ingestion import DEFAULT_SEX, NormalizedFacilityLocation, NormalizedStudy

logger = logging.getLogger(__name__)

SOURCE_NAME = "ClinicalTrials.gov v2"
MAX_RETRIES = 3
BACKOFF_BASE_SECONDS = 1.0
RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})
MIN_PAGE_SIZE = 1
MAX_PAGE_SIZE = 50
DEFAULT_OVERALL_STATUS = ("RECRUITING",)
VALID_SEXES = frozenset({"FEMALE", "MALE", "ALL"})

# --- Upstream DTOs (v2 wire format) -----------------------------------------------------------


class _UpstreamModel(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class _IdentificationModule(_UpstreamModel):
    nct_id: str = Field(alias="nctId")
    brief_title: str = Field(alias="briefTitle")
    official_title: str | None = Field(default=None, alias="officialTitle")


class _StatusModule(_UpstreamModel):
    overall_status: str = Field(alias="overallStatus")


class _DesignModule(_UpstreamModel):
    phases: list[str] = Field(default_factory=list)


class _ConditionsModule(_UpstreamModel):
    conditions: list[str] = Field(default_factory=list)


class _Intervention(_UpstreamModel):
    type: str | None = None
    name: str | None = None
    description: str | None = None


class _ArmsInterventionsModule(_UpstreamModel):
    interventions: list[_Intervention] = Field(default_factory=list)


class _EligibilityModule(_UpstreamModel):
    eligibility_criteria: str | None = Field(default=None, alias="eligibilityCriteria")
    healthy_volunteers: bool | None = Field(default=None, alias="healthyVolunteers")
    sex: str | None = None
    minimum_age: str | None = Field(default=None, alias="minimumAge")
    maximum_age: str | None = Field(default=None, alias="maximumAge")


class _Contact(_UpstreamModel):
    name: str | None = None
    email: str | None = None


class _GeoPoint(_UpstreamModel):
    lat: float
    lon: float


class _Location(_UpstreamModel):
    facility: str | None = None
    status: str | None = None
    city: str | None = None
    state: str | None = None
    zip: str | None = None
    country: str | None = None
    contacts: list[_Contact] = Field(default_factory=list)
    geo_point: _GeoPoint | None = Field(default=None, alias="geoPoint")


class _ContactsLocationsModule(_UpstreamModel):
    locations: list[_Location] = Field(default_factory=list)


class _ProtocolSection(_UpstreamModel):
    identification_module: _IdentificationModule = Field(alias="identificationModule")
    status_module: _StatusModule = Field(alias="statusModule")
    design_module: _DesignModule = Field(default_factory=_DesignModule, alias="designModule")
    conditions_module: _ConditionsModule = Field(
        default_factory=_ConditionsModule, alias="conditionsModule"
    )
    arms_interventions_module: _ArmsInterventionsModule = Field(
        default_factory=_ArmsInterventionsModule, alias="armsInterventionsModule"
    )
    eligibility_module: _EligibilityModule = Field(
        default_factory=_EligibilityModule, alias="eligibilityModule"
    )
    contacts_locations_module: _ContactsLocationsModule = Field(
        default_factory=_ContactsLocationsModule, alias="contactsLocationsModule"
    )


class _Study(_UpstreamModel):
    protocol_section: _ProtocolSection = Field(alias="protocolSection")


class _StudiesResponse(_UpstreamModel):
    studies: list[_Study] = Field(default_factory=list)


# --- Normalization helpers --------------------------------------------------------------------

_AGE_PATTERN = re.compile(r"^\s*(\d+)\s+(year|month|week|day|hour|minute)s?\s*$", re.IGNORECASE)
# Integer division truncates on purpose: an "18 Months" minimum means the patient is not yet 2,
# so 1 is the conservative whole-year bound; sub-year limits collapse to 0.
_UNITS_PER_YEAR: dict[str, int | None] = {
    "year": 1,
    "month": 12,
    "week": 52,
    "day": 365,
    "hour": None,
    "minute": None,
}


def normalize_age_years(raw_age: str | None) -> int | None:
    """Convert a v2 age string (e.g. `"18 Months"`) to whole years; `None` if absent/unparseable."""
    if not raw_age:
        return None
    match = _AGE_PATTERN.match(raw_age)
    if match is None:
        return None
    units_per_year = _UNITS_PER_YEAR[match.group(2).lower()]
    if units_per_year is None:
        return 0
    return int(match.group(1)) // units_per_year


def normalize_sex(raw_sex: str | None) -> str:
    """Uppercase the v2 sex enum; anything missing or unrecognized means no sex restriction."""
    candidate = (raw_sex or "").strip().upper()
    return candidate if candidate in VALID_SEXES else DEFAULT_SEX


def _normalize_phase(phases: list[str]) -> str | None:
    return "/".join(phases) if phases else None


def _normalize_location(location: _Location) -> NormalizedFacilityLocation | None:
    facility_name = (location.facility or "").strip()
    if not facility_name:
        return None  # Facility.facility_name is NOT NULL; an unnamed site cannot be canonicalized
    contact = next((c for c in location.contacts if c.name or c.email), None)
    return NormalizedFacilityLocation(
        facility_name=facility_name,
        city=location.city,
        state=location.state,
        zip_code=location.zip,
        country=location.country,
        latitude=location.geo_point.lat if location.geo_point else None,
        longitude=location.geo_point.lon if location.geo_point else None,
        recruitment_status=location.status,
        local_contact_name=contact.name if contact else None,
        local_contact_email=contact.email if contact else None,
    )


def _normalize_study(study: _Study) -> NormalizedStudy:
    section = study.protocol_section
    identification = section.identification_module
    eligibility = section.eligibility_module
    locations = (_normalize_location(loc) for loc in section.contacts_locations_module.locations)
    return NormalizedStudy(
        nct_id=identification.nct_id,
        brief_title=identification.brief_title,
        official_title=identification.official_title,
        overall_status=section.status_module.overall_status,
        phase=_normalize_phase(section.design_module.phases),
        conditions=section.conditions_module.conditions,
        interventions=[
            intervention.model_dump()
            for intervention in section.arms_interventions_module.interventions
        ],
        eligibility_criteria_raw=eligibility.eligibility_criteria,
        sex=normalize_sex(eligibility.sex),
        min_age_years=normalize_age_years(eligibility.minimum_age),
        max_age_years=normalize_age_years(eligibility.maximum_age),
        healthy_volunteers=bool(eligibility.healthy_volunteers),
        locations=[loc for loc in locations if loc is not None],
    )


# --- Client -----------------------------------------------------------------------------------


class ClinicalTrialsClient:
    """Async ClinicalTrials.gov v2 client with bounded exponential-backoff retries."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        *,
        base_url: str | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = http_client
        self._studies_url = f"{(base_url or get_settings().CTGOV_BASE_URL).rstrip('/')}/studies"
        self._sleep = sleep_fn

    async def fetch_studies(
        self,
        *,
        condition: str | None = None,
        intervention: str | None = None,
        overall_status: list[str] | None = None,
        page_size: int = 20,
    ) -> list[NormalizedStudy]:
        if not MIN_PAGE_SIZE <= page_size <= MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between {MIN_PAGE_SIZE} and {MAX_PAGE_SIZE}.")
        params: dict[str, str | int] = {
            "format": "json",
            "pageSize": page_size,
            "filter.overallStatus": ",".join(overall_status or DEFAULT_OVERALL_STATUS),
        }
        if condition:
            params["query.cond"] = condition
        if intervention:
            params["query.intr"] = intervention

        response = await self._get_with_retry(params)
        try:
            payload = _StudiesResponse.model_validate_json(response.content)
        except ValidationError as exc:
            raise ExternalIntegrationError(
                f"{SOURCE_NAME} returned an unexpected response payload.",
                error_code="CTGOV_INVALID_RESPONSE",
            ) from exc
        return [_normalize_study(study) for study in payload.studies]

    async def _get_with_retry(self, params: dict[str, str | int]) -> httpx.Response:
        attempts = MAX_RETRIES + 1
        for attempt in range(attempts):
            is_last_attempt = attempt == attempts - 1
            try:
                response = await self._http.get(self._studies_url, params=params)
            except httpx.TransportError as exc:  # includes httpx.TimeoutException
                failure = "timeout" if isinstance(exc, httpx.TimeoutException) else "transport"
                if is_last_attempt:
                    raise self._unavailable(attempts, failure) from exc
                await self._backoff(attempt, ctgov_error_type=type(exc).__name__)
                continue

            if response.is_success:
                return response
            if response.status_code not in RETRYABLE_STATUS_CODES:
                raise ExternalIntegrationError(
                    f"{SOURCE_NAME} rejected the request (HTTP {response.status_code}).",
                    error_code="CTGOV_REQUEST_REJECTED",
                )
            if is_last_attempt:
                raise self._unavailable(attempts, f"HTTP {response.status_code}")
            await self._backoff(attempt, ctgov_status_code=response.status_code)

        raise AssertionError("unreachable: the retry loop always returns or raises")

    async def _backoff(
        self,
        attempt: int,
        *,
        ctgov_status_code: int | None = None,
        ctgov_error_type: str | None = None,
    ) -> None:
        delay = BACKOFF_BASE_SECONDS * 2**attempt
        logger.warning(
            "ctgov_request.retried",
            extra={
                "ctgov_attempt": attempt + 1,
                "ctgov_delay_seconds": delay,
                "ctgov_status_code": ctgov_status_code,
                "ctgov_error_type": ctgov_error_type,
            },
        )
        await self._sleep(delay)

    @staticmethod
    def _unavailable(attempts: int, failure: str) -> ExternalIntegrationError:
        return ExternalIntegrationError(
            f"{SOURCE_NAME} unavailable after {attempts} attempts ({failure}).",
            error_code="CTGOV_UNAVAILABLE",
        )
