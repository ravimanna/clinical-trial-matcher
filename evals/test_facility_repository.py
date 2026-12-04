"""FacilityRepository (US-1.3 MDM, US-1.4 directory) against real Postgres with per-test rollback.

All facilities are synthetic.
"""

import hashlib
from typing import Any

import pytest
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.hashing import facility_canonical_key
from app.models import Facility
from app.repositories import FacilityRepository
from app.schemas import NormalizedFacilityLocation
from evals.helpers import count_rows

BOSTON_HOSPITAL = ("Synthetic General Hospital", "Boston", "Massachusetts", "United States")


def _location(
    name: str = BOSTON_HOSPITAL[0],
    city: str | None = BOSTON_HOSPITAL[1],
    state: str | None = BOSTON_HOSPITAL[2],
    country: str | None = BOSTON_HOSPITAL[3],
    **fields: Any,
) -> NormalizedFacilityLocation:
    return NormalizedFacilityLocation(
        facility_name=name, city=city, state=state, country=country, **fields
    )


# --- Canonical key ----------------------------------------------------------------------------


def test_canonical_key_matches_documented_normalized_form() -> None:
    expected = hashlib.sha256(
        b"synthetic general hospital|boston|massachusetts|united states"
    ).hexdigest()

    assert facility_canonical_key(*BOSTON_HOSPITAL) == expected
    assert len(expected) == 64 and expected == expected.lower()


@pytest.mark.parametrize(
    "variant",
    [
        ("SYNTHETIC GENERAL HOSPITAL", "BOSTON", "MASSACHUSETTS", "UNITED STATES"),
        ("  Synthetic   General\tHospital ", " Boston", "Massachusetts  ", "United  States"),
        ("synthetic general hospital", "boston", "massachusetts", "united states"),
    ],
)
def test_canonical_key_ignores_case_and_whitespace(variant: tuple[str, str, str, str]) -> None:
    assert facility_canonical_key(*variant) == facility_canonical_key(*BOSTON_HOSPITAL)


def test_canonical_key_treats_none_as_empty() -> None:
    assert facility_canonical_key("Site", None, None, None) == (
        facility_canonical_key("Site", "", "  ", "")
    )


@pytest.mark.parametrize(
    "different",
    [
        ("Synthetic General Hospital", "Cambridge", "Massachusetts", "United States"),
        ("Synthetic General Hospital", None, "Massachusetts", "United States"),
        ("Synthetic General", "Hospital Boston", "Massachusetts", "United States"),
    ],
)
def test_canonical_key_distinguishes_different_sites(
    different: tuple[str, str | None, str, str],
) -> None:
    assert facility_canonical_key(*different) != facility_canonical_key(*BOSTON_HOSPITAL)


# --- upsert_many ------------------------------------------------------------------------------


async def test_upsert_many_collapses_duplicates_and_merges_missing_geo(
    db_session: AsyncSession,
) -> None:
    repository = FacilityRepository(db_session)

    facilities = await repository.upsert_many(
        [
            _location(),
            _location("SYNTHETIC general hospital ", "boston", zip_code="02114"),
            _location(latitude=42.36, longitude=-71.06),
        ]
    )

    key = facility_canonical_key(*BOSTON_HOSPITAL)
    assert list(facilities) == [key]
    facility = facilities[key]
    assert facility.facility_name == "Synthetic General Hospital"  # first spelling wins
    assert (facility.zip_code, facility.latitude, facility.longitude) == ("02114", 42.36, -71.06)
    assert await count_rows(db_session, Facility) == 1


async def test_upsert_many_reuses_canonical_facility_across_studies(
    db_session: AsyncSession,
) -> None:
    repository = FacilityRepository(db_session)
    first = await repository.upsert_many([_location()])
    await db_session.commit()

    second = await repository.upsert_many([_location("synthetic GENERAL hospital", "BOSTON")])

    key = facility_canonical_key(*BOSTON_HOSPITAL)
    assert second[key].id == first[key].id
    assert await count_rows(db_session, Facility) == 1


async def test_upsert_many_backfills_only_missing_values(db_session: AsyncSession) -> None:
    repository = FacilityRepository(db_session)
    await repository.upsert_many([_location()])
    await db_session.commit()

    [facility] = (
        await repository.upsert_many(
            [_location(zip_code="02114", latitude=42.36, longitude=-71.06)]
        )
    ).values()

    assert (facility.zip_code, facility.latitude, facility.longitude) == ("02114", 42.36, -71.06)


async def test_upsert_many_never_overwrites_existing_values(db_session: AsyncSession) -> None:
    repository = FacilityRepository(db_session)
    await repository.upsert_many([_location(zip_code="02114", latitude=42.36, longitude=-71.06)])
    await db_session.commit()

    [facility] = (
        await repository.upsert_many(
            [
                _location(zip_code="99999", latitude=1.0, longitude=2.0),
                _location(zip_code=None, latitude=None, longitude=None),
            ]
        )
    ).values()
    await db_session.commit()
    await db_session.refresh(facility)

    assert (facility.zip_code, facility.latitude, facility.longitude) == ("02114", 42.36, -71.06)


async def test_upsert_many_ignores_half_coordinate_pairs(db_session: AsyncSession) -> None:
    repository = FacilityRepository(db_session)
    await repository.upsert_many([_location()])
    await db_session.commit()

    [facility] = (await repository.upsert_many([_location(latitude=42.36)])).values()

    assert (facility.latitude, facility.longitude) == (None, None)


async def test_upsert_many_with_no_locations_is_a_no_op(db_session: AsyncSession) -> None:
    assert await FacilityRepository(db_session).upsert_many([]) == {}


# --- list_facilities --------------------------------------------------------------------------


@pytest.fixture
async def directory(db_session: AsyncSession) -> FacilityRepository:
    repository = FacilityRepository(db_session)
    await repository.upsert_many(
        [
            _location("Charlie Cancer Center", "Boston", "Massachusetts"),
            _location("Alpha Medical Center", "Boston", "Massachusetts"),
            _location("Echo Clinic", "Worcester", "Massachusetts"),
            _location("Bravo Hospital", "Austin", "Texas"),
            _location("Delta Research Institute", "Boston", "Texas"),
        ]
    )
    await db_session.commit()
    return repository


async def test_list_facilities_paginates_in_name_order(directory: FacilityRepository) -> None:
    pages = [await directory.list_facilities(limit=2, offset=offset) for offset in (0, 2, 4)]

    assert [total for _, total in pages] == [5, 5, 5]
    assert [[f.facility_name for f in items] for items, _ in pages] == [
        ["Alpha Medical Center", "Bravo Hospital"],
        ["Charlie Cancer Center", "Delta Research Institute"],
        ["Echo Clinic"],
    ]


async def test_list_facilities_breaks_name_ties_by_id(
    db_session: AsyncSession, directory: FacilityRepository
) -> None:
    await directory.upsert_many([_location("Alpha Medical Center", "Dallas", "Texas")])

    items, _ = await directory.list_facilities(limit=2)

    assert [f.facility_name for f in items] == ["Alpha Medical Center"] * 2
    assert items[0].id < items[1].id


@pytest.mark.parametrize(
    ("state", "city", "expected_names"),
    [
        (
            "  massachusetts ",
            None,
            ["Alpha Medical Center", "Charlie Cancer Center", "Echo Clinic"],
        ),
        (
            None,
            "BOSTON",
            ["Alpha Medical Center", "Charlie Cancer Center", "Delta Research Institute"],
        ),
        ("texas", " boston", ["Delta Research Institute"]),
        ("Nowhere", None, []),
    ],
)
async def test_list_facilities_filters_case_insensitively_and_trimmed(
    directory: FacilityRepository,
    state: str | None,
    city: str | None,
    expected_names: list[str],
) -> None:
    items, total = await directory.list_facilities(state=state, city=city)

    assert [f.facility_name for f in items] == expected_names
    assert total == len(expected_names)


async def test_list_facilities_blank_filter_means_no_filter(directory: FacilityRepository) -> None:
    _, total = await directory.list_facilities(state="   ", city="")

    assert total == 5


async def test_list_facilities_page_past_end_keeps_filtered_total(
    directory: FacilityRepository,
) -> None:
    items, total = await directory.list_facilities(state="Massachusetts", limit=2, offset=10)

    assert items == []
    assert total == 3


async def test_list_facilities_never_loads_study_links(directory: FacilityRepository) -> None:
    items, _ = await directory.list_facilities(limit=1)

    # lazy='raise' (from raiseload) rather than an implicit lazy load, which under asyncio would
    # surface as a confusing MissingGreenlet far from the query that caused it.
    with pytest.raises(InvalidRequestError, match="lazy='raise'"):
        _ = items[0].study_facilities
