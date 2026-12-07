"""Reference-data refresh endpoints (US-3.2): HTTP transport only."""

from fastapi import APIRouter

from app.core.dependencies import ReferenceDataServiceDep
from app.schemas.zip_centroid import ZipCentroidRefreshRequest, ZipCentroidRefreshResult

router = APIRouter(prefix="/reference-data", tags=["reference-data"])


@router.post(
    "/zip-centroids/refresh",
    response_model=ZipCentroidRefreshResult,
    description=(
        "Download the US Census ZCTA Gazetteer (the latest published year, or `year`) and make "
        "the zip-code centres used for site distances match it. The whole file is validated "
        "before anything changes; a Census failure is a 502 and keeps the loaded data. Safe to "
        "repeat. Run once at setup, then about once a year."
    ),
)
async def refresh_zip_centroids(
    request: ZipCentroidRefreshRequest, service: ReferenceDataServiceDep
) -> ZipCentroidRefreshResult:
    return await service.refresh_zip_centroids(request)
