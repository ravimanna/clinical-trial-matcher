"""Order a trial's sites by straight-line distance from a patient (US-3.2). Pure: no I/O.

A missing or unusable location never removes a site: an unmeasurable site is listed after the
measured ones, and a patient without a location sees every site. Only a *measured* distance
beyond the radius, or a *recorded* non-recruiting status, leaves a site out, and both are counted.
"""

import math

from app.domain.eligibility_prefilter import RECRUITING_STATUS
from app.schemas.study_site import (
    DistanceStatus,
    GeoPoint,
    NearbySites,
    StudySiteRead,
    StudySiteRecord,
)

# Mean Earth radius (IUGG). Haversine over a sphere is within ~0.5% of geodesic distance, well
# inside the uncertainty of "can this patient reach this site".
EARTH_RADIUS_MILES = 3958.8


def geo_point(latitude: float | None, longitude: float | None) -> GeoPoint | None:
    """A usable point, or None: a half-recorded or out-of-range location is unknown, never 0."""
    if latitude is None or longitude is None:
        return None
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    return GeoPoint(latitude=latitude, longitude=longitude)


def haversine_miles(origin: GeoPoint, destination: GeoPoint) -> float:
    lat1, lat2 = math.radians(origin.latitude), math.radians(destination.latitude)
    d_lat = lat2 - lat1
    d_lon = math.radians(destination.longitude - origin.longitude)
    a = math.sin(d_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lon / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def _recruitment_status(site: StudySiteRecord) -> str | None:
    return (site.recruitment_status or "").strip().upper() or None


def _site_read(
    site: StudySiteRecord, status: DistanceStatus, distance: float | None = None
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
    )


def _by_name(site: StudySiteRecord) -> tuple[str, str]:
    return site.facility_name.casefold(), str(site.facility_id)


def select_nearby_sites(
    sites: list[StudySiteRecord],
    patient_location: GeoPoint | None,
    *,
    radius_miles: float,
    recruiting_only: bool,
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

    if patient_location is None:
        return NearbySites(
            sites=[
                _site_read(site, DistanceStatus.PATIENT_LOCATION_UNKNOWN)
                for site in sorted(eligible, key=_by_name)
            ],
            patient_location_known=False,
            beyond_radius_count=0,
            not_recruiting_count=not_recruiting_count,
        )

    measured: list[tuple[float, StudySiteRecord]] = []
    unmeasured: list[StudySiteRecord] = []
    for site in eligible:
        site_location = geo_point(site.latitude, site.longitude)
        if site_location is None:
            unmeasured.append(site)
        else:
            measured.append((haversine_miles(patient_location, site_location), site))

    within = [(distance, site) for distance, site in measured if distance <= radius_miles]
    within.sort(key=lambda pair: (pair[0], str(pair[1].facility_id)))
    return NearbySites(
        sites=[_site_read(site, DistanceStatus.MEASURED, distance) for distance, site in within]
        + [
            _site_read(site, DistanceStatus.SITE_LOCATION_UNKNOWN)
            for site in sorted(unmeasured, key=_by_name)
        ],
        patient_location_known=True,
        beyond_radius_count=len(measured) - len(within),
        not_recruiting_count=not_recruiting_count,
    )
