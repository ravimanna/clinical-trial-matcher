"""Study ingestion, catalog and searchable-representation endpoints (US-1.2, US-1.4, US-1.5,
US-3.1): HTTP transport only."""

from fastapi import APIRouter

from app.core.dependencies import IngestionActorContextDep, StudyServiceDep
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.routers.params import NctIdPath
from app.schemas.study import (
    PaginatedStudiesResponse,
    StudyDetailRead,
    StudyEmbeddingRefreshRequest,
    StudyEmbeddingRefreshResult,
    StudyIngestRequest,
    StudyIngestResponse,
)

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
