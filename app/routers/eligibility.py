"""Eligibility endpoints (US-2.4): evaluate one pair, list matches. HTTP transport only."""

import uuid

from fastapi import APIRouter

from app.core.dependencies import ClinicalActorContextDep, EligibilityServiceDep
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.routers.params import NctIdQuery, PatientIdQuery
from app.schemas.eligibility import (
    EligibilityEvaluateRequest,
    EligibilityStatus,
    PaginatedTrialMatchesResponse,
    TrialMatchDetailRead,
    TrialMatchRead,
)

router = APIRouter(prefix="/eligibility", tags=["eligibility"])


@router.post(
    "/evaluate",
    response_model=TrialMatchRead,
    status_code=200,
    description=(
        "Evaluate one (patient, trial) pair: deterministic pre-filter, then LLM clause reasoning "
        "(skipped when the pre-filter fails unless `force_llm`). Upserts the pair's match and "
        "appends a `MATCH_EVALUATED` audit entry. Safe to repeat. `X-Actor-ID` is required: "
        "every clinical evaluation must be attributable to a person."
    ),
)
async def evaluate_pair(
    request: EligibilityEvaluateRequest,
    service: EligibilityServiceDep,
    actor: ClinicalActorContextDep,
) -> TrialMatchRead:
    return await service.evaluate_pair(request, actor)


@router.get("/matches", response_model=PaginatedTrialMatchesResponse)
async def list_matches(
    service: EligibilityServiceDep,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
    patient_id: PatientIdQuery = None,
    nct_id: NctIdQuery = None,
    overall_status: EligibilityStatus | None = None,
) -> PaginatedTrialMatchesResponse:
    return await service.list_matches(
        limit=limit,
        offset=offset,
        patient_id=patient_id,
        nct_id=nct_id,
        overall_status=overall_status,
    )


@router.get(
    "/matches/{match_id}",
    response_model=TrialMatchDetailRead,
    description=(
        "One match in full, for clinician review: the criteria as evaluated, the patient chart "
        "as the model saw it (rebuilt from the audit ledger and verified), and whether either "
        "has changed since."
    ),
)
async def get_match(match_id: uuid.UUID, service: EligibilityServiceDep) -> TrialMatchDetailRead:
    return await service.get_match(match_id)
