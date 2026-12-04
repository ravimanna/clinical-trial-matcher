"""Canonical research-facility master data (US-1.3) and the facility directory query (US-1.4)."""

from collections.abc import Sequence

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, raiseload

from app.models.facility import Facility
from app.repositories.pagination import paginate
from app.schemas.ingestion import NormalizedFacilityLocation, missing_field_updates


def _missing_geo_updates(
    current: Facility | NormalizedFacilityLocation, incoming: NormalizedFacilityLocation
) -> dict[str, object]:
    """The single fill-only-missing geo rule, shared by the in-memory merge and the DB backfill.

    Latitude/longitude are only ever taken together: combining one entry's latitude with
    another's longitude could fabricate a point that is neither hospital.
    """
    updates = missing_field_updates(current, incoming, ("zip_code",))
    has_incoming_point = incoming.latitude is not None and incoming.longitude is not None
    if current.latitude is None and current.longitude is None and has_incoming_point:
        updates["latitude"] = incoming.latitude
        updates["longitude"] = incoming.longitude
    return updates


def _fill_missing_geo(
    current: NormalizedFacilityLocation, incoming: NormalizedFacilityLocation
) -> NormalizedFacilityLocation:
    updates = _missing_geo_updates(current, incoming)
    return current.model_copy(update=updates) if updates else current


def _merge_locations(
    locations: Sequence[NormalizedFacilityLocation],
) -> dict[str, NormalizedFacilityLocation]:
    """Collapse duplicates by canonical key; first spelling wins, missing geo data is filled."""
    merged: dict[str, NormalizedFacilityLocation] = {}
    for location in locations:
        key = location.canonical_key
        current = merged.get(key)
        merged[key] = location if current is None else _fill_missing_geo(current, location)
    return merged


def _backfill(facility: Facility, incoming: NormalizedFacilityLocation) -> None:
    """Fill only missing values: curated non-null master data is never overwritten."""
    for field, value in _missing_geo_updates(facility, incoming).items():
        setattr(facility, field, value)


def _new_facility(canonical_key: str, location: NormalizedFacilityLocation) -> Facility:
    return Facility(
        canonical_key=canonical_key,
        facility_name=location.facility_name,
        city=location.city,
        state=location.state,
        zip_code=location.zip_code,
        country=location.country,
        latitude=location.latitude,
        longitude=location.longitude,
    )


def _matches_case_insensitive(
    stmt: Select[Facility], column: InstrumentedAttribute[str | None], value: str | None
) -> Select[Facility]:
    normalized = (value or "").strip().lower()
    if not normalized:
        return stmt
    return stmt.where(func.lower(func.trim(column)) == normalized)


class FacilityRepository:
    """Upserts canonical facilities and serves the paginated facility directory."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert_many(
        self, locations: Sequence[NormalizedFacilityLocation]
    ) -> dict[str, Facility]:
        merged = _merge_locations(locations)
        if not merged:
            return {}

        existing = await self._session.scalars(
            select(Facility).where(Facility.canonical_key.in_(merged.keys()))
        )
        facilities = {facility.canonical_key: facility for facility in existing}
        for key, location in merged.items():
            facility = facilities.get(key)
            if facility is None:
                # Known limitation: two concurrent ingestions inserting the same new key can still
                # race on the unique index; INSERT ... ON CONFLICT is the follow-up if that occurs.
                facilities[key] = facility = _new_facility(key, location)
                self._session.add(facility)
            else:
                _backfill(facility, location)

        await self._session.flush()
        return facilities

    async def list_facilities(
        self,
        *,
        state: str | None = None,
        city: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Facility], int]:
        # The directory DTO never exposes study links: raiseload makes any access fail loudly
        # instead of attempting an implicit lazy load (illegal under asyncio).
        stmt = select(Facility).options(raiseload(Facility.study_facilities))
        stmt = _matches_case_insensitive(stmt, Facility.state, state)
        stmt = _matches_case_insensitive(stmt, Facility.city, city)

        return await paginate(
            self._session,
            stmt,
            Facility.facility_name.asc(),
            Facility.id.asc(),
            limit=limit,
            offset=offset,
        )
