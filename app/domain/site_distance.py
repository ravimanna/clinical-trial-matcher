"""Order a trial's sites by straight-line distance from a patient (US-3.2). Pure: no I/O.

A missing or unusable location never removes a site: an unmeasurable site is listed after the
measured ones, and a patient without a location sees every site. Only a *measured* distance
beyond the radius, or a *recorded* non-recruiting status, leaves a site out, and both are counted.

The registry places each site at its city's centre. A US site's zip-code centre (Census ZCTA, from
our own table) is more precise and is preferred, but only when it agrees with the registry's
point: a mistyped zip code must never move a site out of the radius.
"""

import math
import re
from collections.abc import Iterable, Mapping

from app.domain.eligibility_prefilter import RECRUITING_STATUS
from app.schemas.study_site import (
    DistanceStatus,
    GeoPoint,
    LocationPrecision,
    NearbySites,
    NearestSiteStatus,
    PatientLocationPrecision,
    StudySiteRead,
    StudySiteRecord,
)

# Mean Earth radius (IUGG). Haversine over a sphere is within ~0.5% of geodesic distance, well
# inside the uncertainty of "can this patient reach this site".
EARTH_RADIUS_MILES = 3958.8
# A zip centre this far from the registry's city point means the zip code is wrong (or names a
# different place), so the city point is kept. Large enough for a metro area's suburbs.
MAX_ZIP_CENTRE_OFFSET_MILES = 25.0
US_COUNTRY = "united states"
_ZIP_CODE = re.compile(r"^(\d{5})(?:-\d{4})?$")


def geo_point(latitude: float | None, longitude: float | None) -> GeoPoint | None:
    """A usable point, or None: a half-recorded or out-of-range location is unknown, never 0."""
    if latitude is None or longitude is None:
        return None
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    return GeoPoint(latitude=latitude, longitude=longitude)


def normalize_zip(value: str | None) -> str | None:
    """The 5-digit zip code (a ZIP+4 suffix is dropped), or None if it is not one."""
    match = _ZIP_CODE.match((value or "").strip())
    return match.group(1) if match else None


def _is_us(country: str | None) -> bool:
    return (country or "").strip().casefold() == US_COUNTRY


def zip_codes_to_look_up(sites: Iterable[StudySiteRecord], patient_zip: str | None) -> set[str]:
    """The zip codes whose centres the distance rule may use: US sites' and the patient's."""
    candidates = [normalize_zip(site.zip_code) for site in sites if _is_us(site.country)]
    candidates.append(normalize_zip(patient_zip))
    return {zip_code for zip_code in candidates if zip_code is not None}


def resolve_site_location(
    site: StudySiteRecord, zip_centres: Mapping[str, GeoPoint]
) -> tuple[GeoPoint | None, LocationPrecision | None]:
    """The zip centre when it agrees with the registry's point, else the registry's point.

    Without a registry point there is nothing to check a zip centre against, so the site stays
    "location unknown" (listed, never dropped) rather than risk a mistyped zip removing it.
    """
    registry_point = geo_point(site.latitude, site.longitude)
    if registry_point is None:
        return None, None
    zip_code = normalize_zip(site.zip_code) if _is_us(site.country) else None
    zip_centre = zip_centres.get(zip_code) if zip_code is not None else None
    if (
        zip_centre is not None
        and haversine_miles(zip_centre, registry_point) <= MAX_ZIP_CENTRE_OFFSET_MILES
    ):
        return zip_centre, LocationPrecision.ZIP_CENTRE
    return registry_point, LocationPrecision.CITY_CENTRE


def resolve_patient_location(
    latitude: float | None,
    longitude: float | None,
    zip_code: str | None,
    zip_centres: Mapping[str, GeoPoint],
) -> tuple[GeoPoint | None, PatientLocationPrecision | None]:
    """The recorded coordinates, else the centre of the patient's zip code, else unknown."""
    recorded = geo_point(latitude, longitude)
    if recorded is not None:
        return recorded, PatientLocationPrecision.RECORDED
    normalized = normalize_zip(zip_code)
    zip_centre = zip_centres.get(normalized) if normalized is not None else None
    if zip_centre is not None:
        return zip_centre, PatientLocationPrecision.ZIP_CENTRE
    return None, None


def haversine_miles(origin: GeoPoint, destination: GeoPoint) -> float:
    lat1, lat2 = math.radians(origin.latitude), math.radians(destination.latitude)
    d_lat = lat2 - lat1
    d_lon = math.radians(destination.longitude - origin.longitude)
    a = math.sin(d_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lon / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def _recruitment_status(site: StudySiteRecord) -> str | None:
    return (site.recruitment_status or "").strip().upper() or None


def _site_read(
    site: StudySiteRecord,
    status: DistanceStatus,
    precision: LocationPrecision | None,
    distance: float | None = None,
) -> StudySiteRead:
    return StudySiteRead(
        facility_id=site.facility_id,
        facility_name=site.facility_name,
        city=site.city,
        state=site.state,
        zip_code=site.zip_code,
        country=site.country,
        recruitment_status=site.recruitment_status,
        recruitment_status_known=_recruitment_status(site) is not None,
        local_contact_name=site.local_contact_name,
        local_contact_email=site.local_contact_email,
        # Rounded for display only: the radius test uses the exact distance.
        distance_miles=round(distance, 1) if distance is not None else None,
        distance_status=status,
        location_precision=precision,
    )


def _by_name(site: StudySiteRecord) -> tuple[str, str]:
    return site.facility_name.casefold(), str(site.facility_id)


def select_nearby_sites(
    sites: list[StudySiteRecord],
    patient_location: GeoPoint | None,
    *,
    radius_miles: float,
    recruiting_only: bool,
    zip_centres: Mapping[str, GeoPoint] | None = None,
) -> NearbySites:
    """Measured sites within the radius nearest first, then sites of unknown distance.

    With `recruiting_only`, a site whose status is unrecorded is kept (flagged by
    `recruitment_status_known=False`); only a recorded non-recruiting status removes it.
    """
    eligible = [
        site
        for site in sites
        if not recruiting_only or _recruitment_status(site) in (None, RECRUITING_STATUS)
    ]
    not_recruiting_count = len(sites) - len(eligible)
    resolved = {site.facility_id: resolve_site_location(site, zip_centres or {}) for site in sites}

    if patient_location is None:
        return NearbySites(
            sites=[
                _site_read(
                    site, DistanceStatus.PATIENT_LOCATION_UNKNOWN, resolved[site.facility_id][1]
                )
                for site in sorted(eligible, key=_by_name)
            ],
            patient_location_known=False,
            beyond_radius_count=0,
            not_recruiting_count=not_recruiting_count,
        )

    measured: list[tuple[float, StudySiteRecord]] = []
    unmeasured: list[StudySiteRecord] = []
    for site in eligible:
        site_location, _ = resolved[site.facility_id]
        if site_location is None:
            unmeasured.append(site)
        else:
            measured.append((haversine_miles(patient_location, site_location), site))

    within = [(distance, site) for distance, site in measured if distance <= radius_miles]
    within.sort(key=lambda pair: (pair[0], str(pair[1].facility_id)))
    return NearbySites(
        sites=[
            _site_read(site, DistanceStatus.MEASURED, resolved[site.facility_id][1], distance)
            for distance, site in within
        ]
        + [
            _site_read(site, DistanceStatus.SITE_LOCATION_UNKNOWN, None)
            for site in sorted(unmeasured, key=_by_name)
        ],
        patient_location_known=True,
        beyond_radius_count=len(measured) - len(within),
        not_recruiting_count=not_recruiting_count,
    )


def nearest_measured_sites(
    nearby: NearbySites, limit: int
) -> tuple[list[StudySiteRead], NearestSiteStatus]:
    """The `limit` nearest measured sites within the radius, and why there are none if none.

    Sites of unknown distance are never among them (no distance to rank by), but the caller still
    lists the trial or patient: an empty result is a status, never a reason to drop anyone.
    """
    if not nearby.patient_location_known:
        return [], NearestSiteStatus.PATIENT_LOCATION_UNKNOWN
    measured = [site for site in nearby.sites if site.distance_status is DistanceStatus.MEASURED]
    if not measured:
        return [], NearestSiteStatus.NONE_WITHIN_RADIUS
    return measured[:limit], NearestSiteStatus.WITHIN_RADIUS
