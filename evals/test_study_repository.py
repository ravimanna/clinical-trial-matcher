"""StudyRepository (US-1.2 upsert, US-1.3 link sync, US-1.4 catalog) against real Postgres.

Facilities are arranged through FacilityRepository.upsert_many, exactly as the ingestion service
will call it. All studies and contacts are synthetic.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Facility, Study, StudyFacility
from app.repositories import FacilityRepository, StudyRepository
from app.schemas import NormalizedFacilityLocation, NormalizedStudy
from evals.helpers import count_rows

NCT_ID = "NCT09990001"


def _site(name: str, city: str = "Boston", **fields: Any) -> NormalizedFacilityLocation:
    return NormalizedFacilityLocation(
        facility_name=name, city=city, state="Massachusetts", country="United States", **fields
    )


SITE_A = _site("Synthetic General Hospital", recruitment_status="RECRUITING")
SITE_B = _site("Synthetic Cancer Center", "Cambridge", recruitment_status="NOT_YET_RECRUITING")


def _study(nct_id: str = NCT_ID, **overrides: Any) -> NormalizedStudy:
    fields: dict[str, Any] = {
        "nct_id": nct_id,
        "brief_title": "Synthetic Study of Drug X",
        "official_title": "A Phase 2 Synthetic Study of Drug X",
        "overall_status": "RECRUITING",
        "phase": "PHASE2",
        "conditions": ["Breast Cancer"],
        "interventions": [{"type": "DRUG", "name": "Drug X", "description": None}],
        "eligibility_criteria_raw": "Inclusion Criteria:\n* ECOG 0-1",
        "sex": "FEMALE",
        "min_age_years": 18,
        "max_age_years": 75,
        "healthy_volunteers": False,
        "locations": [SITE_A, SITE_B],
    }
    return NormalizedStudy(**(fields | overrides))


async def _upsert(session: AsyncSession, normalized: NormalizedStudy) -> tuple[Study, bool]:
    facilities = await FacilityRepository(session).upsert_many(normalized.locations)
    return await StudyRepository(session).upsert_study(normalized, facilities)


def _links_by_name(study: Study) -> dict[str, StudyFacility]:
    return {link.facility.facility_name: link for link in study.study_facilities}


# --- upsert_study -----------------------------------------------------------------------------


async def test_upsert_inserts_new_study_with_site_links(db_session: AsyncSession) -> None:
    before = datetime.now(UTC)

    study, created = await _upsert(db_session, _study())

    assert created is True
    assert study.nct_id == NCT_ID
    assert (study.brief_title, study.overall_status, study.phase) == (
        "Synthetic Study of Drug X",
        "RECRUITING",
        "PHASE2",
    )
    assert study.conditions == ["Breast Cancer"]
    assert study.interventions == [{"type": "DRUG", "name": "Drug X", "description": None}]
    assert (study.sex, study.min_age_years, study.max_age_years) == ("FEMALE", 18, 75)
    assert study.last_synced_at.utcoffset() == timedelta(0)
    assert study.last_synced_at >= before
    links = _links_by_name(study)
    assert set(links) == {"Synthetic General Hospital", "Synthetic Cancer Center"}
    assert links["Synthetic Cancer Center"].recruitment_status == "NOT_YET_RECRUITING"
    assert await count_rows(db_session, StudyFacility) == 2


async def test_reupsert_updates_in_place_without_duplicating(db_session: AsyncSession) -> None:
    original, _ = await _upsert(db_session, _study())
    original_id, first_synced_at = original.id, original.last_synced_at
    await db_session.commit()

    updated, created = await _upsert(
        db_session,
        _study(
            brief_title="Synthetic Study of Drug X (Amended)",
            overall_status="ACTIVE_NOT_RECRUITING",
            min_age_years=21,
            max_age_years=None,
            conditions=["Breast Cancer", "HER2-positive Breast Cancer"],
        ),
    )

    assert created is False
    assert updated.id == original_id
    assert await count_rows(db_session, Study) == 1
    assert updated.brief_title == "Synthetic Study of Drug X (Amended)"
    assert updated.overall_status == "ACTIVE_NOT_RECRUITING"
    assert (updated.min_age_years, updated.max_age_years) == (21, None)
    assert updated.conditions == ["Breast Cancer", "HER2-positive Breast Cancer"]
    assert updated.last_synced_at > first_synced_at
    assert await count_rows(db_session, StudyFacility) == 2


async def test_duplicate_hospital_in_one_study_becomes_one_merged_link(
    db_session: AsyncSession,
) -> None:
    duplicate_listings = [
        _site("Synthetic General Hospital", recruitment_status="RECRUITING"),
        _site(
            "  SYNTHETIC general hospital",
            "BOSTON",
            local_contact_name="Alex Example",
            local_contact_email="alex@example.org",
        ),
    ]

    study, _ = await _upsert(db_session, _study(locations=duplicate_listings))

    [link] = study.study_facilities
    assert (link.recruitment_status, link.local_contact_name, link.local_contact_email) == (
        "RECRUITING",
        "Alex Example",
        "alex@example.org",
    )
    assert await count_rows(db_session, StudyFacility) == 1
    assert await count_rows(db_session, Facility) == 1


async def test_reupsert_removes_stale_links_but_keeps_canonical_facility(
    db_session: AsyncSession,
) -> None:
    await _upsert(db_session, _study(locations=[SITE_A, SITE_B]))
    await db_session.commit()

    refreshed_a = SITE_A.model_copy(update={"recruitment_status": "COMPLETED"})
    study, _ = await _upsert(db_session, _study(locations=[refreshed_a]))
    await db_session.commit()

    links = _links_by_name(study)
    assert set(links) == {"Synthetic General Hospital"}
    assert links["Synthetic General Hospital"].recruitment_status == "COMPLETED"
    assert await count_rows(db_session, StudyFacility) == 1
    assert await count_rows(db_session, Facility) == 2  # Synthetic Cancer Center outlives the link


async def test_upsert_rejects_locations_without_canonical_facility(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(ValueError, match="no canonical Facility"):
        await StudyRepository(db_session).upsert_study(_study(), facilities_by_key={})

    assert await count_rows(db_session, Study) == 0


# --- get_by_nct_id ----------------------------------------------------------------------------


async def test_get_by_nct_id_eagerly_loads_sites_and_facilities(db_session: AsyncSession) -> None:
    await _upsert(db_session, _study())
    await db_session.commit()
    db_session.expunge_all()  # force a real query so the eager-load options are exercised

    study = await StudyRepository(db_session).get_by_nct_id(NCT_ID)

    assert study is not None
    # Attribute access below would raise MissingGreenlet if any of it were lazy-loaded.
    assert {link.facility.city for link in study.study_facilities} == {"Boston", "Cambridge"}


async def test_get_by_nct_id_returns_none_when_unknown(db_session: AsyncSession) -> None:
    assert await StudyRepository(db_session).get_by_nct_id("NCT00000000") is None


async def test_get_for_evaluation_loads_trial_facts_but_never_sites(
    db_session: AsyncSession,
) -> None:
    await _upsert(db_session, _study())
    await db_session.commit()
    db_session.expunge_all()  # force a real query so the loader options are exercised

    study = await StudyRepository(db_session).get_for_evaluation(NCT_ID)

    assert study is not None and study.nct_id == NCT_ID
    with pytest.raises(InvalidRequestError, match="lazy='raise'"):
        _ = study.study_facilities


# --- list_studies -----------------------------------------------------------------------------


async def test_list_studies_paginates_most_recently_synced_first(
    db_session: AsyncSession,
) -> None:
    for nct_id in ("NCT09990001", "NCT09990002", "NCT09990003"):
        await _upsert(db_session, _study(nct_id, locations=[SITE_A]))
    await db_session.commit()
    repository = StudyRepository(db_session)

    first_page, total = await repository.list_studies(limit=2, offset=0)
    second_page, second_total = await repository.list_studies(limit=2, offset=2)

    assert (total, second_total) == (3, 3)
    assert [s.nct_id for s in first_page] == ["NCT09990003", "NCT09990002"]
    assert [s.nct_id for s in second_page] == ["NCT09990001"]


async def test_list_studies_breaks_sync_time_ties_by_nct_id(db_session: AsyncSession) -> None:
    tie = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    for nct_id in ("NCT09990009", "NCT09990004"):
        study, _ = await _upsert(db_session, _study(nct_id, locations=[]))
        study.last_synced_at = tie
    await db_session.commit()

    studies, total = await StudyRepository(db_session).list_studies()

    assert total == 2
    assert [s.nct_id for s in studies] == ["NCT09990004", "NCT09990009"]


async def test_list_studies_does_not_load_sites(db_session: AsyncSession) -> None:
    await _upsert(db_session, _study())
    await db_session.commit()
    db_session.expunge_all()  # drop the upsert's already-loaded instances

    [study], _ = await StudyRepository(db_session).list_studies()

    # The model default is lazy="selectin"; a summary page must not pay for every site.
    assert "study_facilities" in sa_inspect(study).unloaded
    with pytest.raises(InvalidRequestError):
        _ = study.study_facilities
