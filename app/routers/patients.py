"""Synthetic patient registry endpoints (US-2.1): seed, generate, list, get. HTTP transport only."""

from typing import Annotated

from fastapi import APIRouter, Path

from app.core.dependencies import SeedActorContextDep, SyntheticPatientServiceDep
from app.routers.pagination import DEFAULT_LIMIT, LimitQuery, OffsetQuery
from app.schemas.synthetic_patient import (
    PaginatedSyntheticPatientsResponse,
    SyntheticPatientGenerateRequest,
    SyntheticPatientGenerateResult,
    SyntheticPatientRead,
    SyntheticPatientSeedRequest,
    SyntheticPatientSeedResult,
)

router = APIRouter(prefix="/patients", tags=["patients"])

# Mirrors synthetic_patients.patient_id, so oversized input is a 422 rather than a lookup.
PatientIdPath = Annotated[str, Path(max_length=64)]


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
    return await service.list(limit=limit, offset=offset)


@router.get("/{patient_id}", response_model=SyntheticPatientRead)
async def get_patient(
    patient_id: PatientIdPath, service: SyntheticPatientServiceDep
) -> SyntheticPatientRead:
    return await service.get(patient_id)
