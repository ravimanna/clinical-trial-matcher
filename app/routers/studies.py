"""Study ingestion, catalog, searchable-representation and site-distance endpoints (US-1.2,
US-1.4, US-1.5, US-3.1, US-3.2): HTTP transport only."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.core.dependencies import IngestionActorContextDep, StudyServiceDep, StudySiteServiceDep
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.routers.params import NctIdPath, PatientIdRequiredQuery
from app.schemas.study import (
    PaginatedStudiesResponse,
    StudyDetailRead,
    StudyEmbeddingRefreshRequest,
    StudyEmbeddingRefreshResult,
    StudyIngestRequest,
    StudyIngestResponse,
)
from app.schemas.study_site import (
    SITE_RADIUS_DEFAULT_MILES,
    SITE_RADIUS_MAX_MILES,
    PaginatedStudySitesResponse,
)

RadiusMilesQuery = Annotated[float, Query(gt=0, le=SITE_RADIUS_MAX_MILES)]

router = APIRouter(prefix="/studies", tags=["studies"])


# Static path registered before "/{nct_id}" so it can never be captured as a study ID.
@router.post("/ingest", response_model=StudyIngestResponse)
async def ingest_studies(
    request: StudyIngestRequest,
    service: StudyServiceDep,
    actor: IngestionActorContextDep,
) -> StudyIngestResponse:
    return await service.ingest_studies(request, actor)


@router.post(
    "/embeddings/refresh",
    response_model=StudyEmbeddingRefreshResult,
    description=(
        "Create or refresh the searchable representation of up to `limit` trials whose one is "
        "missing or out of date (e.g. after an outage during ingestion). Safe to repeat."
    ),
)
async def refresh_study_embeddings(
    request: StudyEmbeddingRefreshRequest, service: StudyServiceDep
) -> StudyEmbeddingRefreshResult:
    return await service.refresh_criteria_embeddings(request)


@router.get("", response_model=PaginatedStudiesResponse)
async def list_studies(
    service: StudyServiceDep,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> PaginatedStudiesResponse:
    return await service.list_studies(limit=limit, offset=offset)


@router.get("/{nct_id}", response_model=StudyDetailRead)
async def get_study(nct_id: NctIdPath, service: StudyServiceDep) -> StudyDetailRead:
    return await service.get_study(nct_id)


@router.get(
    "/{nct_id}/sites",
    response_model=PaginatedStudySitesResponse,
    description=(
        "The trial's sites within `radius_miles` of the patient, nearest first, by straight-line "
        "distance (never driving distance). Sites of unknown distance follow, flagged; when the "
        "patient's location is unknown every site is listed, flagged. Sites left out are counted "
        "in `beyond_radius_count` and `not_recruiting_count`."
    ),
)
async def list_study_sites(
    nct_id: NctIdPath,
    patient_id: PatientIdRequiredQuery,
    service: StudySiteServiceDep,
    radius_miles: RadiusMilesQuery = SITE_RADIUS_DEFAULT_MILES,
    recruiting_only: bool = True,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> PaginatedStudySitesResponse:
    return await service.list_study_sites(
        nct_id,
        patient_id=patient_id,
        radius_miles=radius_miles,
        recruiting_only=recruiting_only,
        limit=limit,
        offset=offset,
    )
