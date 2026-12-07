"""StudySiteService (US-3.2) against real Postgres. All patients and sites are synthetic.

Each test runs in the conftest per-test transaction; `commit()` only releases a savepoint.
"""

import logging
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ResourceNotFoundError
from app.repositories import (
    FacilityRepository,
    StudyRepository,
    SyntheticPatientRepository,
    ZipCentroidRepository,
)
from app.schemas import DistanceStatus, SyntheticPatientUpsertInput
from app.schemas.study_site import LocationPrecision, PatientLocationPrecision
from app.schemas.zip_centroid import ZipCentroidRecord
from app.services import StudySiteService
from evals.helpers import core_patient, eligibility_study, facility_location

NCT_ID = "NCT09990301"
PATIENT_ID, UNLOCATED_PATIENT_ID = "SYNTH-PT-301", "SYNTH-PT-302"
ZIP_ONLY_PATIENT_ID = "SYNTH-PT-303"
# Boston; distinctive enough that a leak into a log line cannot be a coincidence.
PATIENT_LOCATION = {
    "city": "Boston",
    "state": "MA",
    "zip_code": "02118",
    "latitude": 42.3601,
    "longitude": -71.0589,
}

SITES = [
    facility_location(
        "Synthetic Worcester Site",
        "Worcester",
        latitude=42.2626,
        longitude=-71.8023,
        recruitment_status="RECRUITING",
    ),
    facility_location(
        "Synthetic Cambridge Site",
        "Cambridge",
        zip_code="02138",
        latitude=42.3736,
        longitude=-71.1097,
        recruitment_status="RECRUITING",
    ),
    facility_location(
        "Synthetic New York Site",
        "New York",
        "New York",
        latitude=40.7128,
        longitude=-74.0060,
        recruitment_status="RECRUITING",
    ),
    facility_location("Synthetic Unmapped Site", "Springfield", recruitment_status=None),
    facility_location(
        "Synthetic Closed Site",
        "Lowell",
        latitude=42.6334,
        longitude=-71.3162,
        recruitment_status="COMPLETED",
    ),
]


async def _add_patient(session: AsyncSession, patient_id: str, **changes: Any) -> None:
    data = core_patient("SYNTH-PT-001").model_dump(mode="json") | {"patient_id": patient_id}
    await SyntheticPatientRepository(session).upsert_patient(
        SyntheticPatientUpsertInput.model_validate(data | changes)
    )


@pytest.fixture
async def service(db_session: AsyncSession) -> StudySiteService:
    await _add_patient(db_session, PATIENT_ID, **PATIENT_LOCATION)
    await _add_patient(
        db_session,
        UNLOCATED_PATIENT_ID,
        city=None,
        state=None,
        zip_code=None,
        latitude=None,
        longitude=None,
    )
    await _add_patient(
        db_session,
        ZIP_ONLY_PATIENT_ID,
        city=None,
        state=None,
        zip_code="02138",
        latitude=None,
        longitude=None,
    )
    study = eligibility_study(NCT_ID, locations=SITES)
    facilities = await FacilityRepository(db_session).upsert_many(study.locations)
    await StudyRepository(db_session).upsert_study(study, facilities)
    await db_session.commit()
    return StudySiteService(
        StudyRepository(db_session),
        SyntheticPatientRepository(db_session),
        ZipCentroidRepository(db_session),
    )


async def _load_zip_centres(session: AsyncSession) -> None:
    # The Census centre of 02138 (Harvard Square), ~0.6 mi from the registry's Cambridge point.
    await ZipCentroidRepository(session).replace_all(
        [ZipCentroidRecord(zip_code="02138", latitude=42.37954, longitude=-71.13243)],
        source_vintage="2026 ZCTA Gazetteer",
    )
    await session.commit()


async def test_stored_sites_are_listed_nearest_first_then_unknown_distance(
    service: StudySiteService,
) -> None:
    page = await service.list_study_sites(NCT_ID, patient_id=PATIENT_ID, radius_miles=100)

    assert [(site.city, site.distance_status) for site in page.items] == [
        ("Cambridge", DistanceStatus.MEASURED),
        ("Worcester", DistanceStatus.MEASURED),
        ("Springfield", DistanceStatus.SITE_LOCATION_UNKNOWN),
    ]
    assert page.items[2].recruitment_status_known is False
    assert (page.total, page.beyond_radius_count, page.not_recruiting_count) == (3, 1, 1)
    assert (page.distance_basis, page.radius_miles, page.patient_location_known) == (
        "STRAIGHT_LINE_MILES",
        100,
        True,
    )


async def test_pages_follow_the_distance_order(service: StudySiteService) -> None:
    second = await service.list_study_sites(
        NCT_ID, patient_id=PATIENT_ID, radius_miles=500, limit=2, offset=2
    )

    assert [site.city for site in second.items] == ["New York", "Springfield"]
    assert (second.total, second.limit, second.offset) == (4, 2, 2)


async def test_patient_without_a_location_still_gets_every_recruiting_site(
    service: StudySiteService,
) -> None:
    page = await service.list_study_sites(NCT_ID, patient_id=UNLOCATED_PATIENT_ID, radius_miles=1)

    assert page.total == 4 and page.patient_location_known is False
    assert {site.distance_status for site in page.items} == {
        DistanceStatus.PATIENT_LOCATION_UNKNOWN
    }


async def test_unknown_patient_or_study_is_not_found(service: StudySiteService) -> None:
    with pytest.raises(ResourceNotFoundError, match="SYNTH-PT-399"):
        await service.list_study_sites(NCT_ID, patient_id="SYNTH-PT-399")
    with pytest.raises(ResourceNotFoundError, match="NCT09990399"):
        await service.list_study_sites("NCT09990399", patient_id=PATIENT_ID)


async def test_site_listing_logs_no_patient_location(
    service: StudySiteService, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    await service.list_study_sites(NCT_ID, patient_id=PATIENT_ID)

    [listed] = [r for r in caplog.records if r.getMessage() == "study_sites.listed"]
    assert listed.study_sites_listed == 3  # type: ignore[attr-defined]
    # Every attribute of every record, not just the message: `extra` lands in the JSON payload.
    logged = " ".join(str(value) for record in caplog.records for value in vars(record).values())
    for value in ("42.3601", "-71.0589", "02118", "Boston"):
        assert value not in logged, f"patient location {value!r} was logged"


async def test_sites_with_a_known_zip_code_are_measured_from_its_centre(
    service: StudySiteService, db_session: AsyncSession
) -> None:
    before = await service.list_study_sites(NCT_ID, patient_id=PATIENT_ID)
    await _load_zip_centres(db_session)

    after = await service.list_study_sites(NCT_ID, patient_id=PATIENT_ID)

    def precision(page: Any) -> dict[str | None, LocationPrecision | None]:
        return {site.city: site.location_precision for site in page.items}

    # Before the first refresh every site is at its city's centre, and says so.
    assert precision(before)["Cambridge"] is LocationPrecision.CITY_CENTRE
    assert precision(after) == {
        "Cambridge": LocationPrecision.ZIP_CENTRE,
        "Worcester": LocationPrecision.CITY_CENTRE,
        "Springfield": None,
    }
    assert after.patient_location_precision is PatientLocationPrecision.RECORDED


async def test_patient_with_only_a_zip_code_is_measured_after_the_refresh(
    service: StudySiteService, db_session: AsyncSession
) -> None:
    before = await service.list_study_sites(NCT_ID, patient_id=ZIP_ONLY_PATIENT_ID)
    await _load_zip_centres(db_session)

    after = await service.list_study_sites(NCT_ID, patient_id=ZIP_ONLY_PATIENT_ID)

    assert (before.patient_location_known, before.patient_location_precision) == (False, None)
    assert (after.patient_location_known, after.patient_location_precision) == (
        True,
        PatientLocationPrecision.ZIP_CENTRE,
    )
    assert after.items[0].city == "Cambridge"
    assert after.items[0].distance_miles == 0
