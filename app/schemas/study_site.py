"""A trial's sites ordered by distance from one patient (US-3.2).

Distances are straight-line ("as the crow flies") miles, never driving distance. A site or a
patient without a usable recorded location is listed and flagged, never dropped.
"""

from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.pagination import Page

# A navigator's realistic travel range by default; the cap keeps "nearby" meaningful.
SITE_RADIUS_DEFAULT_MILES = 100
SITE_RADIUS_MAX_MILES = 500
DistanceBasis = Literal["STRAIGHT_LINE_MILES"]


class GeoPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class StudySiteRecord(BaseModel):
    """Internal transfer record: one site of one trial, with its recorded location (if any)."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    facility_id: UUID
    facility_name: str
    city: str | None = None
    state: str | None = None
    zip_code: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    recruitment_status: str | None = None
    local_contact_name: str | None = None
    local_contact_email: str | None = None


class DistanceStatus(StrEnum):
    MEASURED = "MEASURED"
    SITE_LOCATION_UNKNOWN = "SITE_LOCATION_UNKNOWN"
    PATIENT_LOCATION_UNKNOWN = "PATIENT_LOCATION_UNKNOWN"


# Why a nearest-site summary (US-3.3, US-3.4) does or does not name a site. A comment, not a
# docstring: a docstring would change the OpenAPI schema US-3.3 already publishes.
class NearestSiteStatus(StrEnum):
    WITHIN_RADIUS = "WITHIN_RADIUS"
    NONE_WITHIN_RADIUS = "NONE_WITHIN_RADIUS"
    PATIENT_LOCATION_UNKNOWN = "PATIENT_LOCATION_UNKNOWN"


class LocationPrecision(StrEnum):
    """Where a site's point comes from. The registry publishes no street address."""

    ZIP_CENTRE = "ZIP_CENTRE"  # Census centre of the site's US zip code: ~1-2 mi in cities
    CITY_CENTRE = "CITY_CENTRE"  # the registry's point, its city's centre: a few miles off


class PatientLocationPrecision(StrEnum):
    RECORDED = "RECORDED"  # the coordinates on the patient's record
    ZIP_CENTRE = "ZIP_CENTRE"  # Census centre of the patient's zip code


class StudySiteRead(BaseModel):
    model_config = ConfigDict(frozen=True)

    facility_id: UUID
    facility_name: str
    city: str | None
    state: str | None
    zip_code: str | None
    country: str | None
    recruitment_status: str | None
    recruitment_status_known: bool = Field(
        description="False when the registry records no status for this site: listed, flagged."
    )
    local_contact_name: str | None
    local_contact_email: str | None
    distance_miles: float | None = Field(
        description=(
            "Straight-line distance from the patient in miles, to 0.1 mi. Not driving distance. "
            "Accurate to a few miles only: the registry places a site at its city's centre point, "
            "not its street address. Null when either location is unknown (see "
            "`distance_status`)."
        )
    )
    distance_status: DistanceStatus
    location_precision: LocationPrecision | None = Field(
        description=(
            "Where the site's point comes from: its zip code's centre, or its city's centre when "
            "the zip code is unknown or disagrees with the city. Null when the site's location "
            "is unknown."
        )
    )


class NearbySites(BaseModel):
    """Internal result of the distance rule: every listed site, and what was left out."""

    model_config = ConfigDict(frozen=True)

    sites: list[StudySiteRead] = Field(default_factory=list)
    patient_location_known: bool
    beyond_radius_count: int
    not_recruiting_count: int


class PaginatedStudySitesResponse(Page[StudySiteRead]):
    total: int = Field(
        description=(
            "Sites listed: those within the radius plus those whose distance is unknown. Sites "
            "left out are counted in `beyond_radius_count` and `not_recruiting_count`."
        )
    )
    radius_miles: float
    distance_basis: DistanceBasis = Field(
        default="STRAIGHT_LINE_MILES",
        description="Distances are straight-line miles, never driving distance.",
    )
    patient_location_known: bool = Field(
        description=(
            "False when the patient has no usable recorded location: every site is then listed "
            "in name order, flagged PATIENT_LOCATION_UNKNOWN, and the radius is not applied."
        )
    )
    patient_location_precision: PatientLocationPrecision | None = Field(
        description=(
            "Where the patient's point comes from: the recorded coordinates, else the centre of "
            "the patient's zip code. Null when neither is recorded."
        )
    )
    beyond_radius_count: int = Field(description="Sites with a known distance beyond the radius.")
    not_recruiting_count: int = Field(
        description=(
            "Sites left out because they are recorded as not recruiting for this trial "
            "(only when `recruiting_only` is true)."
        )
    )
