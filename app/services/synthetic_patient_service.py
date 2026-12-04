"""Synthetic patient registry use cases: seed, generate, list, get (US-2.1)."""

import logging
import random
import time

from app.core.audit_events import AUDIT_ACTION_PATIENT_SEEDED, AUDIT_ENTITY_SYNTHETIC_PATIENT
from app.core.exceptions import ResourceNotFoundError
from app.domain.synthetic_patient_profiles import build_profiles
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.schemas.actor_context import ActorContext
from app.schemas.synthetic_patient import (
    PaginatedSyntheticPatientsResponse,
    SyntheticPatientGenerateRequest,
    SyntheticPatientGenerateResult,
    SyntheticPatientRead,
    SyntheticPatientSeedRequest,
    SyntheticPatientSeedResult,
    SyntheticPatientSummaryRead,
    SyntheticPatientUpsertInput,
)

logger = logging.getLogger(__name__)

SEED_REASON = "Synthetic patient registry seeding"
_MAX_SEED = 2**31


def _generation_reason(request: SyntheticPatientGenerateRequest, seed: int) -> str:
    # Everything needed to rebuild the batch, recorded on each patient's audit entry.
    return (
        f"Generated: scenario={request.scenario} count={request.count} seed={seed} "
        f"missing_workup_rate={request.missing_workup_rate} "
        f"comorbidity_rate={request.comorbidity_rate}"
    )


class SyntheticPatientService:
    def __init__(
        self,
        synthetic_patient_repository: SyntheticPatientRepository,
        audit_log_repository: AuditLogRepository,
    ) -> None:
        self._patients = synthetic_patient_repository
        self._audit = audit_log_repository

    async def seed(
        self,
        request: SyntheticPatientSeedRequest,
        actor: ActorContext,
        *,
        reason: str = SEED_REASON,
    ) -> SyntheticPatientSeedResult:
        """Upsert and audit every patient inside the caller's single transaction.

        Each audit row shares the transaction of the upsert it records (21 CFR Part 11), so a
        failure part-way through leaves neither patients nor ledger entries behind.
        """
        started = time.perf_counter()
        summaries: list[SyntheticPatientSummaryRead] = []
        created_count = 0
        for item in request.patients:
            snapshot = item.model_dump(mode="json")
            patient, created = await self._patients.upsert_patient(
                SyntheticPatientUpsertInput.model_validate(snapshot)
            )
            created_count += created
            await self._audit.log_event(
                entity_type=AUDIT_ENTITY_SYNTHETIC_PATIENT,
                entity_id=patient.patient_id,
                action=AUDIT_ACTION_PATIENT_SEEDED,
                actor_id=actor.actor_id,
                actor_role=actor.actor_role,
                reason_for_change=reason,
                payload_snapshot=snapshot,
            )
            summaries.append(SyntheticPatientSummaryRead.model_validate(patient))

        result = SyntheticPatientSeedResult(
            seeded_count=len(summaries),
            created_count=created_count,
            updated_count=len(summaries) - created_count,
            patients=summaries,
        )
        logger.info(
            "patients.seeded",
            extra={
                "patients_seeded": result.seeded_count,
                "patients_created": result.created_count,
                "patients_updated": result.updated_count,
                "patients_latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return result

    async def generate(
        self, request: SyntheticPatientGenerateRequest, actor: ActorContext
    ) -> SyntheticPatientGenerateResult:
        """Build a new batch with the next free IDs, then seed it in the same transaction.

        Not idempotent: every call creates new patients. The seed and parameters go into each
        audit entry, so the batch can be rebuilt against the same registry state.
        """
        seed = (
            request.seed if request.seed is not None else random.SystemRandom().randrange(_MAX_SEED)
        )
        start_number = await self._patients.reserve_next_patient_number()
        profiles = build_profiles(
            scenario=request.scenario,
            count=request.count,
            seed=seed,
            start_number=start_number,
            missing_workup_rate=request.missing_workup_rate,
            comorbidity_rate=request.comorbidity_rate,
        )
        result = await self.seed(profiles, actor, reason=_generation_reason(request, seed))
        logger.info(
            "patients.generated",
            extra={
                "patients_generated": result.created_count,
                "patients_scenario": request.scenario,
            },
        )
        # dict(), not model_dump(): passes the summary models through without re-validating them.
        return SyntheticPatientGenerateResult(**dict(result), seed=seed)

    # Reads are defined last on purpose: a method named `list` shadows the builtin inside the
    # class body, so any later signature annotated `list[...]` would resolve to this method.

    async def get_patient(self, patient_id: str) -> SyntheticPatientRead:
        patient = await self._patients.get_by_patient_id(patient_id)
        if patient is None:
            raise ResourceNotFoundError(f"Synthetic patient {patient_id} not found.")
        return SyntheticPatientRead.model_validate(patient)

    async def list_patients(
        self, *, limit: int = 20, offset: int = 0
    ) -> PaginatedSyntheticPatientsResponse:
        items, total = await self._patients.list_patients(limit=limit, offset=offset)
        return PaginatedSyntheticPatientsResponse(
            items=[SyntheticPatientSummaryRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )
