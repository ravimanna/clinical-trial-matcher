"""Idempotent synthetic patient upserts and directory reads (US-2.1)."""

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import Integer, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.clock import utc_now
from app.models.synthetic_patient import SyntheticPatient
from app.repositories.pagination import paginate
from app.schemas.synthetic_patient import SYNTHETIC_PATIENT_ID_PREFIX, SyntheticPatientUpsertInput

# Arbitrary app-wide key for pg_advisory_xact_lock: serializes ID reservation across requests.
_PATIENT_NUMBER_LOCK_KEY = 72_001
_NUMBERED_ID_PATTERN = rf"^{SYNTHETIC_PATIENT_ID_PREFIX}(\d+)$"

# Directory pages expose only summary columns; deferring the clinical JSONB arrays skips parsing
# them for every row, and raiseload makes any accidental access fail loudly instead of lazy-loading.
_SUMMARY_ONLY = [
    defer(column, raiseload=True)
    for column in (
        SyntheticPatient.conditions,
        SyntheticPatient.biomarkers,
        SyntheticPatient.lab_results,
        SyntheticPatient.medications,
    )
]


def _apply_patient_fields(patient: SyntheticPatient, data: SyntheticPatientUpsertInput) -> None:
    # Field names match the columns; model_dump returns fresh lists/dicts, so nothing is shared
    # with the caller's record (or the audit snapshot built from it).
    for field, value in data.model_dump(exclude={"patient_id"}).items():
        setattr(patient, field, value)


class SyntheticPatientRepository:
    """Persistence for `SyntheticPatient` profiles; the caller owns the transaction."""

    def __init__(self, session: AsyncSession, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._session = session
        # Injected so tests can order timestamps deterministically instead of sleeping.
        self._clock = clock

    async def upsert_patient(
        self, data: SyntheticPatientUpsertInput
    ) -> tuple[SyntheticPatient, bool]:
        patient = await self.get_by_patient_id(data.patient_id)
        created = patient is None
        if patient is None:
            patient = SyntheticPatient(patient_id=data.patient_id)
            self._session.add(patient)
        else:
            # Bumped on every re-seed, even when the values are unchanged (an ORM `onupdate` would
            # skip that no-op UPDATE): a re-seed is an audited event and moves the patient to the
            # top of the directory. Application clock, so rows in one batch stay distinct.
            patient.updated_at = self._clock()
        _apply_patient_fields(patient, data)
        await self._session.flush()
        return patient, created

    async def reserve_next_patient_number(self) -> int:
        """1 + the highest numeric `SYNTH-PT-<n>` stored, held until this transaction ends.

        The transaction-scoped advisory lock makes concurrent callers wait, so two batches can
        never compute the same start number (which would surface as a unique-key violation).
        """
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": _PATIENT_NUMBER_LOCK_KEY}
        )
        number = func.substring(SyntheticPatient.patient_id, _NUMBERED_ID_PATTERN).cast(Integer)
        highest = await self._session.scalar(select(func.max(number)))
        return (highest or 0) + 1

    async def get_by_patient_id(self, patient_id: str) -> SyntheticPatient | None:
        return await self._session.scalar(
            select(SyntheticPatient).where(SyntheticPatient.patient_id == patient_id)
        )

    async def list_patients(
        self, *, limit: int = 20, offset: int = 0
    ) -> tuple[list[SyntheticPatient], int]:
        return await paginate(
            self._session,
            select(SyntheticPatient).options(*_SUMMARY_ONLY),
            SyntheticPatient.updated_at.desc(),
            SyntheticPatient.patient_id.asc(),
            limit=limit,
            offset=offset,
        )
