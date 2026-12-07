"""Reference-data refresh (US-3.2): US zip-code centres from the Census ZCTA Gazetteer.

Run by an operator once at setup, then about once a year after Census publishes a new file. The
data barely changes within a decade, and a missing zip code only falls back to the city centre.
Not audited: reference data records no clinical decision.
"""

import logging
import time

from app.clients.census_gazetteer_client import CensusGazetteerClient
from app.repositories.zip_centroid_repository import ZipCentroidRepository
from app.schemas.zip_centroid import ZipCentroidRefreshRequest, ZipCentroidRefreshResult

logger = logging.getLogger(__name__)


class ReferenceDataService:
    def __init__(
        self,
        census_gazetteer_client: CensusGazetteerClient,
        zip_centroid_repository: ZipCentroidRepository,
    ) -> None:
        self._census = census_gazetteer_client
        self._zip_centroids = zip_centroid_repository

    async def refresh_zip_centroids(
        self, request: ZipCentroidRefreshRequest
    ) -> ZipCentroidRefreshResult:
        """Download and validate the whole file first; only then change the table."""
        started = time.perf_counter()
        dataset = await self._census.fetch_zip_centroids(request.year)
        changes = await self._zip_centroids.replace_all(
            dataset.records, source_vintage=dataset.source_vintage
        )
        unchanged = changes.inserted == changes.updated == changes.removed == 0

        logger.info(
            "zip_centroids.refreshed",
            extra={
                "zip_centroids_source_vintage": dataset.source_vintage,
                "zip_centroids_loaded": len(dataset.records),
                "zip_centroids_inserted": changes.inserted,
                "zip_centroids_updated": changes.updated,
                "zip_centroids_removed": changes.removed,
                "zip_centroids_latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return ZipCentroidRefreshResult(
            source_vintage=dataset.source_vintage,
            source_url=dataset.source_url,
            loaded=len(dataset.records),
            inserted=changes.inserted,
            updated=changes.updated,
            removed=changes.removed,
            unchanged=unchanged,
        )
