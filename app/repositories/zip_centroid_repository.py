"""US zip-code centre points (US-3.2): reference data, replaced whole by the operator refresh."""

from collections.abc import Collection, Sequence
from typing import TypeVar

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.zip_centroid import ZipCentroid
from app.schemas.study_site import GeoPoint
from app.schemas.zip_centroid import ZipCentroidChanges, ZipCentroidRecord

# Stays well under asyncpg's 32,767 bind parameters per statement.
_BATCH_SIZE = 5_000

ItemT = TypeVar("ItemT")


def _batches(items: Sequence[ItemT]) -> list[Sequence[ItemT]]:
    return [items[start : start + _BATCH_SIZE] for start in range(0, len(items), _BATCH_SIZE)]


class ZipCentroidRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_by_zip_codes(self, zip_codes: Collection[str]) -> dict[str, GeoPoint]:
        """The centre of each known zip code; unknown zip codes are simply absent."""
        if not zip_codes:
            return {}
        rows = await self._session.execute(
            select(ZipCentroid.zip_code, ZipCentroid.latitude, ZipCentroid.longitude).where(
                ZipCentroid.zip_code.in_(sorted(zip_codes))
            )
        )
        return {
            row.zip_code: GeoPoint(latitude=row.latitude, longitude=row.longitude) for row in rows
        }

    async def replace_all(
        self, records: Sequence[ZipCentroidRecord], *, source_vintage: str
    ) -> ZipCentroidChanges:
        """Make the table hold exactly `records`, writing only what differs.

        A row whose coordinates are unchanged keeps its `source_vintage`: the older file is still
        a true source, and a yearly refresh then reports how many centres actually moved.
        """
        stored = {
            row.zip_code: (row.latitude, row.longitude)
            for row in await self._session.execute(
                select(ZipCentroid.zip_code, ZipCentroid.latitude, ZipCentroid.longitude)
            )
        }
        incoming = {record.zip_code: record for record in records}
        new = [r for zip_code, r in incoming.items() if zip_code not in stored]
        moved = [
            r
            for zip_code, r in incoming.items()
            if zip_code in stored and stored[zip_code] != (r.latitude, r.longitude)
        ]
        gone = sorted(stored.keys() - incoming.keys())

        for batch in _batches(new):
            await self._session.execute(
                insert(ZipCentroid), [_row(r, source_vintage) for r in batch]
            )
        for batch in _batches(moved):
            await self._session.execute(
                update(ZipCentroid), [_row(r, source_vintage) for r in batch]
            )
        for batch in _batches(gone):
            await self._session.execute(delete(ZipCentroid).where(ZipCentroid.zip_code.in_(batch)))
        await self._session.flush()
        return ZipCentroidChanges(inserted=len(new), updated=len(moved), removed=len(gone))


def _row(record: ZipCentroidRecord, source_vintage: str) -> dict[str, object]:
    return {
        "zip_code": record.zip_code,
        "latitude": record.latitude,
        "longitude": record.longitude,
        "source_vintage": source_vintage,
    }
