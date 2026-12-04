"""Study ingestion and catalog endpoints (US-1.2, US-1.4, US-1.5): HTTP transport only."""

from typing import Annotated

from fastapi import APIRouter, Path

from app.core.dependencies import IngestionActorContextDep, StudyServiceDep
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.schemas.study import (
    NCT_ID_MAX_LENGTH,
    NCT_ID_PATTERN,
    PaginatedStudiesResponse,
    StudyDetailRead,
    StudyIngestRequest,
    StudyIngestResponse,
)

router = APIRouter(prefix="/studies", tags=["studies"])

# Same rule as the eligibility request: a malformed or oversized ID is invalid input (422),
# never a "not found".
NctIdPath = Annotated[str, Path(pattern=NCT_ID_PATTERN, max_length=NCT_ID_MAX_LENGTH)]


# Static path registered before "/{nct_id}" so it can never be captured as a study ID.
@router.post("/ingest", response_model=StudyIngestResponse)
async def ingest_studies(
    request: StudyIngestRequest,
    service: StudyServiceDep,
    actor: IngestionActorContextDep,
) -> StudyIngestResponse:
    return await service.ingest_studies(
        request, actor_id=actor.actor_id, actor_role=actor.actor_role
    )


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
