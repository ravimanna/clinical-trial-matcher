"""SyntheticPatientService (US-2.1): seeding, generation, and the same-transaction audit ledger."""

import logging

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ResourceNotFoundError
from app.models import AuditLog, SyntheticPatient
from app.repositories import AuditLogRepository, SyntheticPatientRepository, compute_payload_sha256
from app.schemas import (
    ActorContext,
    SyntheticPatientGenerateRequest,
    SyntheticPatientSummaryRead,
)
from app.services import SyntheticPatientService
from evals.helpers import count_rows, load_core_scenarios

ACTOR = ActorContext(actor_id="informatics-lead-1", actor_role="CLINICAL_INFORMATICS")


def _service(session: AsyncSession) -> SyntheticPatientService:
    return SyntheticPatientService(SyntheticPatientRepository(session), AuditLogRepository(session))


async def test_seeding_twice_is_idempotent_and_audits_every_upsert(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.services.synthetic_patient_service")
    service = _service(db_session)
    n = len(load_core_scenarios().patients)

    first = await service.seed(load_core_scenarios(), ACTOR)
    await db_session.commit()
    second = await service.seed(load_core_scenarios(), ACTOR)

    assert (first.seeded_count, first.created_count, first.updated_count) == (n, n, 0)
    assert (second.seeded_count, second.created_count, second.updated_count) == (n, 0, n)
    assert await count_rows(db_session, SyntheticPatient) == n

    entries = list(await db_session.scalars(select(AuditLog)))
    assert len(entries) == 2 * n
    assert {(e.entity_type, e.action) for e in entries} == {("synthetic_patient", "PATIENT_SEEDED")}
    assert {(e.actor_id, e.actor_role) for e in entries} == {
        ("informatics-lead-1", "CLINICAL_INFORMATICS")
    }
    assert all(compute_payload_sha256(e.payload_snapshot) == e.payload_sha256 for e in entries)
    assert {e.entity_id for e in entries} == {p.patient_id for p in first.patients}

    seeded_logs = [r for r in caplog.records if r.getMessage() == "patients.seeded"]
    assert [vars(r)["patients_updated"] for r in seeded_logs] == [0, n]


async def test_audit_snapshot_is_the_submitted_record(db_session: AsyncSession) -> None:
    request = load_core_scenarios()

    await _service(db_session).seed(request, ACTOR)

    entry = await db_session.scalar(select(AuditLog).where(AuditLog.entity_id == "SYNTH-PT-001"))
    assert entry is not None
    assert entry.payload_snapshot == request.patients[0].model_dump(mode="json")


async def test_get_patient_returns_full_profile(db_session: AsyncSession) -> None:
    service = _service(db_session)
    await service.seed(load_core_scenarios(), ACTOR)

    patient = await service.get("SYNTH-PT-001")

    assert patient.patient_id == "SYNTH-PT-001"
    assert patient.conditions[0].code == "C50.911"
    assert patient.lab_results


async def test_get_patient_raises_not_found(db_session: AsyncSession) -> None:
    with pytest.raises(ResourceNotFoundError, match="SYNTH-PT-404"):
        await _service(db_session).get("SYNTH-PT-404")


# --- generate ---------------------------------------------------------------------------------


def _generate_request(**fields: object) -> SyntheticPatientGenerateRequest:
    return SyntheticPatientGenerateRequest.model_validate(
        {"scenario": "nsclc", "count": 5} | fields
    )


def _ids(patients: list[SyntheticPatientSummaryRead]) -> list[str]:
    return [p.patient_id for p in patients]


async def _profiles(service: SyntheticPatientService, patient_ids: list[str]) -> list[dict]:
    """Full stored profiles minus identity and timestamps, for content comparison."""
    excluded = {"id", "patient_id", "created_at", "updated_at"}
    return [(await service.get(pid)).model_dump(exclude=excluded) for pid in patient_ids]


async def test_generate_continues_numbering_after_existing_patients(
    db_session: AsyncSession,
) -> None:
    service = _service(db_session)
    await service.seed(load_core_scenarios(), ACTOR)  # SYNTH-PT-001..010

    first = await service.generate(_generate_request(seed=1), ACTOR)
    second = await service.generate(_generate_request(seed=1, count=3), ACTOR)

    assert _ids(first.patients) == [f"SYNTH-PT-{n:03d}" for n in range(11, 16)]
    assert _ids(second.patients) == [f"SYNTH-PT-{n:03d}" for n in range(16, 19)]
    assert (first.created_count, first.updated_count) == (5, 0)
    assert await count_rows(db_session, SyntheticPatient) == 18


async def test_generate_records_parameters_on_every_verified_audit_entry(
    db_session: AsyncSession,
) -> None:
    result = await _service(db_session).generate(
        _generate_request(seed=42, missing_workup_rate=0.5, comorbidity_rate=0.0), ACTOR
    )

    entries = list(await db_session.scalars(select(AuditLog)))
    assert len(entries) == result.created_count == 5
    assert {e.reason_for_change for e in entries} == {
        "Generated: scenario=nsclc count=5 seed=42 missing_workup_rate=0.5 comorbidity_rate=0.0"
    }
    assert {(e.actor_id, e.action) for e in entries} == {("informatics-lead-1", "PATIENT_SEEDED")}
    assert all(compute_payload_sha256(e.payload_snapshot) == e.payload_sha256 for e in entries)


async def test_same_seed_reproduces_the_batch_apart_from_ids(db_session: AsyncSession) -> None:
    service = _service(db_session)

    first = await service.generate(_generate_request(seed=9), ACTOR)
    again = await service.generate(_generate_request(seed=9), ACTOR)
    other = await service.generate(_generate_request(seed=10), ACTOR)

    assert not set(_ids(first.patients)) & set(_ids(again.patients))
    assert await _profiles(service, _ids(first.patients)) == await _profiles(
        service, _ids(again.patients)
    )
    assert await _profiles(service, _ids(first.patients)) != await _profiles(
        service, _ids(other.patients)
    )


async def test_generate_without_seed_returns_a_seed_that_reproduces_it(
    db_session: AsyncSession,
) -> None:
    service = _service(db_session)

    result = await service.generate(_generate_request(count=3), ACTOR)
    replay = await service.generate(_generate_request(count=3, seed=result.seed), ACTOR)

    assert await _profiles(service, _ids(result.patients)) == await _profiles(
        service, _ids(replay.patients)
    )
