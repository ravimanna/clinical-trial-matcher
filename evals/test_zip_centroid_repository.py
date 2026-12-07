"""ZipCentroidRepository (US-3.2) against real Postgres, with a few real zip-code centres."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ZipCentroid
from app.repositories import ZipCentroidRepository
from app.schemas import GeoPoint
from app.schemas.zip_centroid import ZipCentroidRecord
from evals.census_fakes import BOSTON_FENWAY, CAMBRIDGE_HARVARD, PHILADELPHIA_UNIVERSITY_CITY


def _record(row: tuple[str, float, float], *, latitude: float | None = None) -> ZipCentroidRecord:
    zip_code, row_latitude, longitude = row
    return ZipCentroidRecord(
        zip_code=zip_code, latitude=latitude or row_latitude, longitude=longitude
    )


async def _vintages(session: AsyncSession) -> dict[str, str]:
    rows = await session.execute(
        select(ZipCentroid.zip_code, ZipCentroid.source_vintage).execution_options(
            populate_existing=True
        )
    )
    return {row.zip_code: row.source_vintage for row in rows}


async def test_find_by_zip_codes_returns_only_known_zip_codes(db_session: AsyncSession) -> None:
    repository = ZipCentroidRepository(db_session)
    await repository.replace_all([_record(BOSTON_FENWAY)], source_vintage="2026 ZCTA Gazetteer")

    found = await repository.find_by_zip_codes({"02215", "99999"})

    assert found == {"02215": GeoPoint(latitude=BOSTON_FENWAY[1], longitude=BOSTON_FENWAY[2])}
    assert await repository.find_by_zip_codes(set()) == {}


async def test_replace_all_reports_inserted_updated_and_removed(db_session: AsyncSession) -> None:
    repository = ZipCentroidRepository(db_session)
    first = await repository.replace_all(
        [_record(BOSTON_FENWAY), _record(CAMBRIDGE_HARVARD)], source_vintage="2025 ZCTA Gazetteer"
    )

    # 2026: Fenway unchanged, Cambridge's centre moved, Philadelphia new, nothing else gone...
    second = await repository.replace_all(
        [
            _record(BOSTON_FENWAY),
            _record(CAMBRIDGE_HARVARD, latitude=42.38),
            _record(PHILADELPHIA_UNIVERSITY_CITY),
        ],
        source_vintage="2026 ZCTA Gazetteer",
    )
    # ...then a file without Fenway.
    third = await repository.replace_all(
        [_record(CAMBRIDGE_HARVARD, latitude=42.38), _record(PHILADELPHIA_UNIVERSITY_CITY)],
        source_vintage="2026 ZCTA Gazetteer",
    )

    assert (first.inserted, first.updated, first.removed) == (2, 0, 0)
    assert (second.inserted, second.updated, second.removed) == (1, 1, 0)
    assert (third.inserted, third.updated, third.removed) == (0, 0, 1)
    # Only rows whose coordinates came from the newer file carry its vintage.
    assert await _vintages(db_session) == {
        "02138": "2026 ZCTA Gazetteer",
        "19104": "2026 ZCTA Gazetteer",
    }


async def test_replace_all_twice_changes_nothing(db_session: AsyncSession) -> None:
    repository = ZipCentroidRepository(db_session)
    records = [_record(BOSTON_FENWAY), _record(CAMBRIDGE_HARVARD)]
    await repository.replace_all(records, source_vintage="2025 ZCTA Gazetteer")

    again = await repository.replace_all(records, source_vintage="2026 ZCTA Gazetteer")

    assert (again.inserted, again.updated, again.removed) == (0, 0, 0)
    # Identical coordinates keep the older vintage: that file is still a true source.
    assert set((await _vintages(db_session)).values()) == {"2025 ZCTA Gazetteer"}
