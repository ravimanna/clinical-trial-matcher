"""Idempotent study upserts, study↔facility link sync (US-1.2/1.3), catalog reads (US-1.4),
candidate-trial retrieval reads (US-3.1) and site-location reads (US-3.2)."""

import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime

from sqlalchemy import Float, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload, selectinload

from app.core.clock import utc_now
from app.models.facility import Facility
from app.models.study import Study
from app.models.study_criteria_embedding import StudyCriteriaEmbedding
from app.models.study_facility import StudyFacility
from app.repositories.pagination import paginate
from app.schemas.candidate_trial import TrialCandidateRecord
from app.schemas.ingestion import (
    NormalizedFacilityLocation,
    NormalizedStudy,
    missing_field_updates,
)
from app.schemas.study import StudyEmbeddingSource
from app.schemas.study_site import StudySiteRecord

_WITH_SITES = selectinload(Study.study_facilities).joinedload(StudyFacility.facility)
_SITE_DETAIL_FIELDS = ("recruitment_status", "local_contact_name", "local_contact_email")


def _merge_site_details(
    locations: Sequence[NormalizedFacilityLocation],
) -> dict[str, NormalizedFacilityLocation]:
    """Collapse a study's repeated listings of one hospital, keeping the first non-null details."""
    merged: dict[str, NormalizedFacilityLocation] = {}
    for location in locations:
        key = location.canonical_key
        current = merged.get(key)
        if current is None:
            merged[key] = location
            continue
        updates = missing_field_updates(current, location, _SITE_DETAIL_FIELDS)
        if updates:
            merged[key] = current.model_copy(update=updates)
    return merged


def _apply_study_fields(study: Study, normalized: NormalizedStudy, synced_at: datetime) -> None:
    study.brief_title = normalized.brief_title
    study.official_title = normalized.official_title
    study.overall_status = normalized.overall_status
    study.phase = normalized.phase
    study.conditions = list(normalized.conditions)
    study.interventions = [dict(intervention) for intervention in normalized.interventions]
    study.eligibility_criteria_raw = normalized.eligibility_criteria_raw
    study.sex = normalized.sex
    study.min_age_years = normalized.min_age_years
    study.max_age_years = normalized.max_age_years
    study.healthy_volunteers = normalized.healthy_volunteers
    # Python clock, not the server default: Postgres now() is the transaction start time, so
    # every study in one ingestion batch would otherwise share an identical timestamp.
    study.last_synced_at = synced_at


def _sync_study_facilities(
    study: Study, desired: Mapping[uuid.UUID, tuple[Facility, NormalizedFacilityLocation]]
) -> None:
    """Make the study's links match the latest payload exactly.

    Existing (study, facility) rows are updated in place rather than deleted and re-inserted, so
    the unit of work's insert-before-delete ordering can never collide with the unique constraint.
    Site details mirror upstream verbatim: the registry is the source of truth for a study's own
    contact and recruitment status, unlike canonical facility master data.
    """
    for link in list(study.study_facilities):
        if link.facility_id not in desired:
            study.study_facilities.remove(link)  # delete-orphan cascade issues the DELETE

    linked = {link.facility_id: link for link in study.study_facilities}
    for facility_id, (facility, site) in desired.items():
        link = linked.get(facility_id)
        if link is None:
            link = StudyFacility(facility=facility)
            study.study_facilities.append(link)
        for field in _SITE_DETAIL_FIELDS:
            setattr(link, field, getattr(site, field))


class StudyRepository:
    """Persistence for `Study` aggregates (the study plus its facility links)."""

    def __init__(self, session: AsyncSession, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._session = session
        # Injected so tests can order timestamps deterministically instead of sleeping.
        self._clock = clock

    async def upsert_study(
        self, normalized: NormalizedStudy, facilities_by_key: Mapping[str, Facility]
    ) -> tuple[Study, bool]:
        sites = _merge_site_details(normalized.locations)
        missing = sites.keys() - facilities_by_key.keys()
        if missing:
            raise ValueError(
                f"{len(missing)} location(s) of {normalized.nct_id} have no canonical Facility; "
                "upsert facilities before the study."
            )

        study = await self.get_by_nct_id(normalized.nct_id)
        created = study is None
        if study is None:
            # An explicit empty collection avoids a lazy load (illegal under asyncio) on append.
            study = Study(nct_id=normalized.nct_id, study_facilities=[])
            self._session.add(study)

        _apply_study_fields(study, normalized, self._clock())
        desired = {
            facilities_by_key[key].id: (facilities_by_key[key], site) for key, site in sites.items()
        }
        _sync_study_facilities(study, desired)
        await self._session.flush()
        return study, created

    async def get_by_nct_id(self, nct_id: str) -> Study | None:
        return await self._session.scalar(
            select(Study).where(Study.nct_id == nct_id).options(_WITH_SITES)
        )

    async def get_for_evaluation(self, nct_id: str) -> Study | None:
        """The study without its sites: eligibility uses only trial facts, and a large trial can
        list hundreds of sites (raiseload overrides the model's lazy="selectin")."""
        return await self._session.scalar(
            select(Study).where(Study.nct_id == nct_id).options(raiseload(Study.study_facilities))
        )

    async def list_for_evaluation(self, nct_ids: Collection[str]) -> list[Study]:
        """Several studies without their sites (see `get_for_evaluation`), by NCT ID."""
        if not nct_ids:
            return []
        result = await self._session.scalars(
            select(Study)
            .where(Study.nct_id.in_(nct_ids))
            .options(raiseload(Study.study_facilities))
            .order_by(Study.nct_id)
        )
        return list(result)

    async def list_studies(self, *, limit: int = 20, offset: int = 0) -> tuple[list[Study], int]:
        # Summaries never expose sites; raiseload overrides the model's lazy="selectin" so a list
        # page does not load every site of every study (and fails loudly if anything tries).
        return await paginate(
            self._session,
            select(Study).options(raiseload(Study.study_facilities)),
            Study.last_synced_at.desc(),
            Study.nct_id.asc(),
            limit=limit,
            offset=offset,
        )

    async def find_retrieval_candidates(
        self,
        *,
        recruiting_status: str,
        patient_age: int | None,
        query_embedding: list[float] | None,
    ) -> list[TrialCandidateRecord]:
        """A superset of the trials the hard rules admit, with each one's distance to the query.

        Only a speed-up: `evaluate_prefilter()` decides. So every condition here is looser than
        the rule it mirrors. Status is a case-insensitive substring match (the rule trims and
        compares exactly); age bounds apply only when the patient's age is recorded (a missing
        age keeps the trial); sex is not filtered (study-side aliases make SQL equality fragile).
        """
        distance = (
            StudyCriteriaEmbedding.embedding.cosine_distance(query_embedding)
            if query_embedding is not None
            else literal(None, Float)
        )
        stmt = (
            select(
                Study.nct_id,
                Study.brief_title,
                Study.overall_status,
                Study.conditions,
                Study.sex,
                Study.min_age_years,
                Study.max_age_years,
                Study.last_synced_at,
                distance.label("cosine_distance"),
            )
            .outerjoin(StudyCriteriaEmbedding, StudyCriteriaEmbedding.study_id == Study.id)
            .where(Study.overall_status.ilike(f"%{recruiting_status}%"))
            .order_by(Study.nct_id)
        )
        if patient_age is not None:
            stmt = stmt.where(
                or_(Study.min_age_years.is_(None), Study.min_age_years <= patient_age),
                or_(Study.max_age_years.is_(None), Study.max_age_years >= patient_age),
            )
        rows = await self._session.execute(stmt)
        return [TrialCandidateRecord.model_validate(row) for row in rows]

    async def list_embedding_sources(self) -> list[StudyEmbeddingSource]:
        """Every study's representation inputs, in NCT ID order (for the operator refresh)."""
        rows = await self._session.execute(
            select(
                Study.id,
                Study.nct_id,
                Study.brief_title,
                Study.conditions,
                Study.eligibility_criteria_raw,
            ).order_by(Study.nct_id)
        )
        return [StudyEmbeddingSource.model_validate(row) for row in rows]

    async def list_sites(self, nct_id: str) -> list[StudySiteRecord] | None:
        """Every site of the study with its recorded location, or None if the study is unknown.

        A column projection, not the ORM aggregate: distance needs only these fields, and a large
        trial can list hundreds of sites.
        """
        study_id = await self._session.scalar(select(Study.id).where(Study.nct_id == nct_id))
        if study_id is None:
            return None
        return (await self.list_sites_for_studies([study_id]))[study_id]

    async def list_sites_for_studies(
        self, study_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[StudySiteRecord]]:
        """Every site of each study, in one query; a study without sites maps to an empty list."""
        sites: dict[uuid.UUID, list[StudySiteRecord]] = {study_id: [] for study_id in study_ids}
        if not sites:
            return sites
        rows = await self._session.execute(
            select(
                StudyFacility.study_id,
                Facility.id.label("facility_id"),
                Facility.facility_name,
                Facility.city,
                Facility.state,
                Facility.zip_code,
                Facility.country,
                Facility.latitude,
                Facility.longitude,
                StudyFacility.recruitment_status,
                StudyFacility.local_contact_name,
                StudyFacility.local_contact_email,
            )
            .join(Facility, StudyFacility.facility_id == Facility.id)
            .where(StudyFacility.study_id.in_(sites))
            .order_by(StudyFacility.study_id, Facility.id)
        )
        for row in rows:
            sites[row.study_id].append(StudySiteRecord.model_validate(row))
        return sites
