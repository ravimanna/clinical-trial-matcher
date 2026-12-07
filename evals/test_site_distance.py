"""Site-distance rule (US-3.2): pure, so no database or network. All sites are synthetic."""

import uuid
from typing import Any

import pytest

from app.domain.site_distance import geo_point, haversine_miles, select_nearby_sites
from app.schemas.study_site import DistanceStatus, GeoPoint, StudySiteRecord

BOSTON = GeoPoint(latitude=42.3601, longitude=-71.0589)
NEW_YORK = GeoPoint(latitude=40.7128, longitude=-74.0060)
LOS_ANGELES = GeoPoint(latitude=34.0522, longitude=-118.2437)
LONDON = GeoPoint(latitude=51.5074, longitude=-0.1278)
PARIS = GeoPoint(latitude=48.8566, longitude=2.3522)

CAMBRIDGE = (42.3736, -71.1097)  # ~3 mi from Boston
WORCESTER = (42.2626, -71.8023)  # ~39 mi
NEW_YORK_SITE = (40.7128, -74.0060)  # ~190 mi


def _site(name: str, location: tuple[float, float] | None, **fields: Any) -> StudySiteRecord:
    latitude, longitude = location if location is not None else (None, None)
    values: dict[str, Any] = {
        "facility_id": uuid.uuid4(),
        "facility_name": name,
        "latitude": latitude,
        "longitude": longitude,
        "recruitment_status": "RECRUITING",
    }
    return StudySiteRecord(**(values | fields))


def _names(sites: list[Any]) -> list[str]:
    return [site.facility_name for site in sites]


@pytest.mark.parametrize(
    ("origin", "destination", "published_miles"),
    [(BOSTON, NEW_YORK, 190), (NEW_YORK, LOS_ANGELES, 2445), (LONDON, PARIS, 213)],
)
def test_haversine_matches_known_city_pair_distances(
    origin: GeoPoint, destination: GeoPoint, published_miles: float
) -> None:
    # Published great-circle distances; a sphere is within ~0.5% of the ellipsoid.
    assert haversine_miles(origin, destination) == pytest.approx(published_miles, rel=0.005)
    assert haversine_miles(destination, origin) == pytest.approx(
        haversine_miles(origin, destination)
    )
    assert haversine_miles(origin, origin) == 0


def test_sites_are_ordered_nearest_first_within_the_radius() -> None:
    sites = [_site("Worcester", WORCESTER), _site("Cambridge", CAMBRIDGE)]

    nearby = select_nearby_sites(sites, BOSTON, radius_miles=100, recruiting_only=True)

    assert _names(nearby.sites) == ["Cambridge", "Worcester"]
    assert all(site.distance_status is DistanceStatus.MEASURED for site in nearby.sites)
    assert nearby.sites[0].distance_miles == pytest.approx(2.8, abs=0.1)
    assert nearby.patient_location_known is True


def test_sites_beyond_the_radius_are_counted_not_listed() -> None:
    sites = [_site("Cambridge", CAMBRIDGE), _site("New York", NEW_YORK_SITE)]

    nearby = select_nearby_sites(sites, BOSTON, radius_miles=100, recruiting_only=True)

    assert _names(nearby.sites) == ["Cambridge"]
    assert nearby.beyond_radius_count == 1


def test_radius_uses_the_exact_distance_and_includes_its_boundary() -> None:
    exact = haversine_miles(BOSTON, GeoPoint(latitude=WORCESTER[0], longitude=WORCESTER[1]))
    sites = [_site("Worcester", WORCESTER)]

    at_boundary = select_nearby_sites(sites, BOSTON, radius_miles=exact, recruiting_only=True)
    just_inside = select_nearby_sites(
        sites, BOSTON, radius_miles=exact - 1e-6, recruiting_only=True
    )

    assert _names(at_boundary.sites) == ["Worcester"]
    assert just_inside.sites == [] and just_inside.beyond_radius_count == 1


def test_sites_without_coordinates_are_kept_last_and_flagged() -> None:
    sites = [
        _site("Zeta Unmapped Clinic", None),
        _site("Worcester", WORCESTER),
        _site("Alpha Unmapped Clinic", None),
    ]

    nearby = select_nearby_sites(sites, BOSTON, radius_miles=1, recruiting_only=True)

    # Worcester is measured and beyond 1 mi; the unmapped sites are never dropped by the radius.
    assert _names(nearby.sites) == ["Alpha Unmapped Clinic", "Zeta Unmapped Clinic"]
    assert {site.distance_status for site in nearby.sites} == {DistanceStatus.SITE_LOCATION_UNKNOWN}
    assert all(site.distance_miles is None for site in nearby.sites)
    assert nearby.beyond_radius_count == 1


def test_patient_without_coordinates_gets_every_site_flagged() -> None:
    sites = [
        _site("New York", NEW_YORK_SITE),
        _site("Cambridge", CAMBRIDGE),
        _site("Unmapped Clinic", None),
    ]

    nearby = select_nearby_sites(sites, None, radius_miles=1, recruiting_only=True)

    assert _names(nearby.sites) == ["Cambridge", "New York", "Unmapped Clinic"]
    assert {site.distance_status for site in nearby.sites} == {
        DistanceStatus.PATIENT_LOCATION_UNKNOWN
    }
    assert all(site.distance_miles is None for site in nearby.sites)
    assert (nearby.patient_location_known, nearby.beyond_radius_count) == (False, 0)


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    [(42.3, None), (None, -71.1), (91.0, -71.1), (42.3, 181.0), (float("nan"), -71.1)],
)
def test_partial_or_out_of_range_coordinates_are_unknown_not_zero(
    latitude: float | None, longitude: float | None
) -> None:
    assert geo_point(latitude, longitude) is None
    site = _site("Bad Coordinates Clinic", None, latitude=latitude, longitude=longitude)

    nearby = select_nearby_sites([site], BOSTON, radius_miles=100, recruiting_only=True)

    # Treated as (0, 0) it would be ~4,600 mi away: dropped as "beyond the radius".
    assert [s.distance_status for s in nearby.sites] == [DistanceStatus.SITE_LOCATION_UNKNOWN]
    assert nearby.beyond_radius_count == 0


def test_unknown_recruitment_status_is_kept_and_flagged() -> None:
    sites = [
        _site("Recruiting", CAMBRIDGE),
        _site("No Status", WORCESTER, recruitment_status=None),
        _site("Blank Status", WORCESTER, recruitment_status="  "),
        _site("Lowercase", CAMBRIDGE, recruitment_status=" recruiting "),
    ]

    nearby = select_nearby_sites(sites, BOSTON, radius_miles=100, recruiting_only=True)

    known = {site.facility_name: site.recruitment_status_known for site in nearby.sites}
    assert known == {
        "Recruiting": True,
        "Lowercase": True,
        "No Status": False,
        "Blank Status": False,
    }
    assert nearby.not_recruiting_count == 0


def test_recruiting_only_counts_the_sites_it_leaves_out() -> None:
    sites = [
        _site("Recruiting", CAMBRIDGE),
        _site("Not Yet", CAMBRIDGE, recruitment_status="NOT_YET_RECRUITING"),
        _site("Completed", None, recruitment_status="COMPLETED"),
    ]

    filtered = select_nearby_sites(sites, BOSTON, radius_miles=100, recruiting_only=True)
    unfiltered = select_nearby_sites(sites, BOSTON, radius_miles=100, recruiting_only=False)

    assert (_names(filtered.sites), filtered.not_recruiting_count) == (["Recruiting"], 2)
    assert len(unfiltered.sites) == 3 and unfiltered.not_recruiting_count == 0
