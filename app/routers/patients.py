"""Synthetic patient registry endpoints (US-2.1) and a patient's candidate trials (US-3.1).

HTTP transport only.
"""

from fastapi import APIRouter

from app.core.dependencies import (
    CandidateTrialServiceDep,
    SeedActorContextDep,
    SyntheticPatientServiceDep,
)
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.routers.params import PatientIdPath
from app.schemas.candidate_trial import PaginatedCandidateTrialsResponse
from app.schemas.synthetic_patient import (
    PaginatedSyntheticPatientsResponse,
    SyntheticPatientGenerateRequest,
    SyntheticPatientGenerateResult,
    SyntheticPatientRead,
    SyntheticPatientSeedRequest,
    SyntheticPatientSeedResult,
)

router = APIRouter(prefix="/patients", tags=["patients"])


@router.post(
    "/seed",
    response_model=SyntheticPatientSeedResult,
    status_code=200,
    description="Upsert caller-supplied patients by `patient_id`. Safe to repeat.",
)
async def seed_patients(
    request: SyntheticPatientSeedRequest,
    service: SyntheticPatientServiceDep,
    actor: SeedActorContextDep,
) -> SyntheticPatientSeedResult:
    return await service.seed(request, actor)


@router.post(
    "/generate",
    response_model=SyntheticPatientGenerateResult,
    status_code=200,
    description=(
        "Build and seed new synthetic patients from a scenario template, using the next free "
        "`SYNTH-PT-<n>` IDs. **Not idempotent:** each call creates additional patients."
    ),
)
async def generate_patients(
    request: SyntheticPatientGenerateRequest,
    service: SyntheticPatientServiceDep,
    actor: SeedActorContextDep,
) -> SyntheticPatientGenerateResult:
    return await service.generate(request, actor)


@router.get("", response_model=PaginatedSyntheticPatientsResponse)
async def list_patients(
    service: SyntheticPatientServiceDep,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> PaginatedSyntheticPatientsResponse:
    return await service.list_patients(limit=limit, offset=offset)


@router.get("/{patient_id}", response_model=SyntheticPatientRead)
async def get_patient(
    patient_id: PatientIdPath, service: SyntheticPatientServiceDep
) -> SyntheticPatientRead:
    return await service.get_patient(patient_id)


@router.get(
    "/{patient_id}/candidate-trials",
    response_model=PaginatedCandidateTrialsResponse,
    description=(
        "Trials the hard rules (recruiting status, age, sex) do not exclude for this patient, "
        "most similar to the chart first. Ranking orders candidates only: `total` counts every "
        "trial that passed the hard rules, and trials beyond this page are not yet evaluated, "
        "never ineligible. Trials without a searchable representation follow, unranked."
    ),
)
async def list_candidate_trials(
    patient_id: PatientIdPath,
    service: CandidateTrialServiceDep,
    limit: LimitQuery = DEFAULT_LIMIT,
    offset: OffsetQuery = 0,
) -> PaginatedCandidateTrialsResponse:
    return await service.list_candidate_trials(patient_id, limit=limit, offset=offset)
