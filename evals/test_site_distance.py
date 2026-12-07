"""Site-distance rule (US-3.2): pure, so no database or network. All sites are synthetic."""

import uuid
from typing import Any

import pytest

from app.domain.site_distance import (
    MAX_ZIP_CENTRE_OFFSET_MILES,
    geo_point,
    haversine_miles,
    nearest_measured_sites,
    normalize_zip,
    resolve_patient_location,
    select_nearby_sites,
    zip_codes_to_look_up,
)
from app.schemas.study_site import (
    DistanceStatus,
    GeoPoint,
    LocationPrecision,
    NearestSiteStatus,
    PatientLocationPrecision,
    StudySiteRecord,
)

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


# --- Zip-code centres --------------------------------------------------------------------------

# The registry places every Boston site at the city's centre; the Census centre of 02215 (Fenway,
# where Dana-Farber is) is ~2 mi away. SYNTH-PT-001 lives a mile from Fenway.
BOSTON_CITY_POINT = (42.35843, -71.05977)
FENWAY_CENTRE = GeoPoint(latitude=42.347635, longitude=-71.103082)
PHILADELPHIA_CENTRE = GeoPoint(latitude=39.958518, longitude=-75.199115)
ZIP_CENTRES = {"02215": FENWAY_CENTRE, "19104": PHILADELPHIA_CENTRE}
PATIENT_NEAR_FENWAY = GeoPoint(latitude=42.3376, longitude=-71.1046)


def _boston_site(zip_code: str | None, country: str | None = "United States") -> StudySiteRecord:
    return _site("Boston Site", BOSTON_CITY_POINT, zip_code=zip_code, country=country)


def _nearby(site: StudySiteRecord, radius_miles: float = 100) -> Any:
    [read] = select_nearby_sites(
        [site],
        PATIENT_NEAR_FENWAY,
        radius_miles=radius_miles,
        recruiting_only=True,
        zip_centres=ZIP_CENTRES,
    ).sites
    return read


def test_us_site_is_measured_from_its_zip_centre() -> None:
    with_zip = _nearby(_boston_site("02215"))
    city_only = select_nearby_sites(
        [_boston_site("02215")], PATIENT_NEAR_FENWAY, radius_miles=100, recruiting_only=True
    ).sites[0]

    assert (with_zip.location_precision, city_only.location_precision) == (
        LocationPrecision.ZIP_CENTRE,
        LocationPrecision.CITY_CENTRE,
    )
    assert with_zip.distance_miles is not None and city_only.distance_miles is not None
    assert with_zip.distance_miles < 1 < city_only.distance_miles


def test_zip_centre_far_from_the_city_point_is_ignored() -> None:
    # A Boston site recorded with a Philadelphia zip code: a typo, ~270 mi from the city point.
    assert (
        haversine_miles(
            GeoPoint(latitude=BOSTON_CITY_POINT[0], longitude=BOSTON_CITY_POINT[1]),
            PHILADELPHIA_CENTRE,
        )
        > MAX_ZIP_CENTRE_OFFSET_MILES
    )

    site = _nearby(_boston_site("19104"), radius_miles=10)

    # Kept at the city point and listed, never moved to Philadelphia and dropped by the radius.
    assert (site.distance_status, site.location_precision) == (
        DistanceStatus.MEASURED,
        LocationPrecision.CITY_CENTRE,
    )


@pytest.mark.parametrize(
    "site",
    [
        _site("Toronto Site", BOSTON_CITY_POINT, zip_code="02215", country="Canada"),
        _site("Unlisted Zip Site", BOSTON_CITY_POINT, zip_code="02199", country="United States"),
        _site("No Zip Site", BOSTON_CITY_POINT, zip_code=None, country="United States"),
    ],
    ids=["non-us", "zip-not-in-table", "no-zip"],
)
def test_non_us_or_unknown_zip_site_keeps_the_registry_point(site: StudySiteRecord) -> None:
    assert _nearby(site).location_precision is LocationPrecision.CITY_CENTRE


def test_site_without_a_registry_point_is_not_placed_by_zip_alone() -> None:
    # Nothing to check the zip code against, so it stays "unknown": listed, never dropped.
    site = _nearby(_site("Unmapped Site", None, zip_code="02215", country="United States"))

    assert (site.distance_status, site.location_precision) == (
        DistanceStatus.SITE_LOCATION_UNKNOWN,
        None,
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("02215", "02215"),
        (" 02215-5450 ", "02215"),
        ("2215", None),
        ("02215-54", None),
        ("SW1A 1AA", None),
        ("", None),
        (None, None),
    ],
)
def test_zip_plus_four_is_matched_on_its_first_five_digits(
    raw: str | None, expected: str | None
) -> None:
    assert normalize_zip(raw) == expected
    if expected is not None:
        assert _nearby(_boston_site(raw)).location_precision is LocationPrecision.ZIP_CENTRE


def test_patient_with_only_a_zip_code_is_measured_from_its_centre() -> None:
    assert resolve_patient_location(None, None, "02215", ZIP_CENTRES) == (
        FENWAY_CENTRE,
        PatientLocationPrecision.ZIP_CENTRE,
    )
    assert resolve_patient_location(None, None, "99999", ZIP_CENTRES) == (None, None)
    assert resolve_patient_location(None, None, None, ZIP_CENTRES) == (None, None)


def test_recorded_patient_coordinates_win_over_the_zip_centre() -> None:
    point, precision = resolve_patient_location(42.3376, -71.1046, "19104", ZIP_CENTRES)

    assert (point, precision) == (PATIENT_NEAR_FENWAY, PatientLocationPrecision.RECORDED)


def test_zip_codes_to_look_up_cover_us_sites_and_the_patient() -> None:
    sites = [
        _boston_site("02215-5450"),
        _boston_site("02138"),
        _boston_site("02215", country="Canada"),
        _boston_site(None),
    ]

    assert zip_codes_to_look_up(sites, "19104") == {"02215", "02138", "19104"}
    assert zip_codes_to_look_up([], None) == set()


def test_nearest_measured_sites_skip_unknown_distances_and_say_why_when_empty() -> None:
    nearby = select_nearby_sites(
        [_site("Worcester", WORCESTER), _site("Unmapped", None), _site("Cambridge", CAMBRIDGE)],
        BOSTON,
        radius_miles=100,
        recruiting_only=True,
    )
    unmapped_only = select_nearby_sites(
        [_site("Unmapped", None)], BOSTON, radius_miles=100, recruiting_only=True
    )
    no_patient = select_nearby_sites(
        [_site("Cambridge", CAMBRIDGE)], None, radius_miles=100, recruiting_only=True
    )

    sites, status = nearest_measured_sites(nearby, limit=1)
    assert (_names(sites), status) == (["Cambridge"], NearestSiteStatus.WITHIN_RADIUS)
    assert _names(nearest_measured_sites(nearby, limit=5)[0]) == ["Cambridge", "Worcester"]
    assert nearest_measured_sites(unmapped_only, limit=3) == (
        [],
        NearestSiteStatus.NONE_WITHIN_RADIUS,
    )
    assert nearest_measured_sites(no_patient, limit=3) == (
        [],
        NearestSiteStatus.PATIENT_LOCATION_UNKNOWN,
    )
