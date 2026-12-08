"""Eligibility endpoints: evaluate one pair and list matches (US-2.4), screen the registry for one
trial (US-3.3), search the catalog for one patient (US-3.4), and clinician sign-off on a match
(US-4.2). HTTP transport only."""

import uuid

from fastapi import APIRouter

from app.core.dependencies import (
    ClinicalActorContextDep,
    CohortScreeningServiceDep,
    EligibilityServiceDep,
    MatchReviewServiceDep,
    PatientSearchServiceDep,
)
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.routers.params import NctIdQuery, PatientIdQuery
from app.schemas.cohort_screening import CohortScreeningRead, CohortScreeningRequest
from app.schemas.eligibility import (
    EligibilityEvaluateRequest,
    EligibilityStatus,
    PaginatedTrialMatchesResponse,
    TrialMatchDetailRead,
    TrialMatchRead,
)
from app.schemas.match_review import (
    MatchReviewCreate,
    MatchReviewRead,
    PaginatedMatchReviewsResponse,
)
from app.schemas.patient_search import PatientSearchRead, PatientSearchRequest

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


@router.post(
    "/cohort-screenings",
    response_model=CohortScreeningRead,
    status_code=200,
    description=(
        "Screen every registry patient against one trial. Only the hard rules exclude; up to "
        "`max_candidates` candidates are evaluated exactly as `/evaluate` would, current results "
        "are reused, and the rest are counted as not yet evaluated (run again to continue). The "
        "shortlist is ordered by verdict, missing workup, then nearest recruiting site, never by "
        "model confidence, and every entry carries its review status (US-4.2). Audited once for "
        "the run and once per stored evaluation. `X-Actor-ID` is required."
    ),
)
async def screen_cohort(
    request: CohortScreeningRequest,
    service: CohortScreeningServiceDep,
    actor: ClinicalActorContextDep,
) -> CohortScreeningRead:
    return await service.screen_cohort(request, actor)


@router.post(
    "/patient-searches",
    response_model=PatientSearchRead,
    status_code=200,
    description=(
        "Search the trial catalog for one patient. Only the hard rules exclude a trial; up to "
        "`max_trials` of the most relevant candidates are evaluated exactly as `/evaluate` would, "
        "current results are reused, and the rest are counted as not yet evaluated (search again "
        "to continue). Results are ordered by verdict, missing workup, then relevance, never by "
        "model confidence; each shows its nearest recruiting sites and its review status "
        "(US-4.2). Ineligible verdicts are counted here and listed by "
        "`/matches`. Audited once for the search and once per stored evaluation. `X-Actor-ID` "
        "is required."
    ),
)
async def search_patient_trials(
    request: PatientSearchRequest,
    service: PatientSearchServiceDep,
    actor: ClinicalActorContextDep,
) -> PatientSearchRead:
    return await service.search_trials(request, actor)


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


@router.post(
    "/matches/{match_id}/reviews",
    response_model=MatchReviewRead,
    status_code=201,
    description=(
        "Accept or reject the AI recommendation, with a reason. Applies to the evaluation the "
        "reviewer saw (`evaluated_at`): refused if the match was re-evaluated since, and an "
        "acceptance is refused while the result is stale. A rejection never changes the AI's "
        "verdict; the match shows `review_status` REJECTED instead. Reviews are only ever added, "
        "and each is audited as `MATCH_REVIEWED`. `X-Actor-ID` is required, and only the "
        "PHYSICIAN and COORDINATOR roles may review."
    ),
)
async def review_match(
    match_id: uuid.UUID,
    request: MatchReviewCreate,
    service: MatchReviewServiceDep,
    actor: ClinicalActorContextDep,
) -> MatchReviewRead:
    return await service.review_match(match_id, request, actor)


@router.get(
    "/matches/{match_id}/reviews",
    response_model=PaginatedMatchReviewsResponse,
    description="Every review of the match, newest first, including those of earlier evaluations.",
)
async def list_match_reviews(
    match_id: uuid.UUID,
    service: MatchReviewServiceDep,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> PaginatedMatchReviewsResponse:
    return await service.list_reviews(match_id, limit=limit, offset=offset)
