"""Idempotent synthetic patient upserts and directory reads (US-2.1), and the screening reads
for cohort screening (US-3.3) and patient search (US-3.4)."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import Integer, Row, Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.clock import utc_now
from app.models.synthetic_patient import SyntheticPatient
from app.repositories.pagination import paginate
from app.schemas.cohort_screening import PatientLocation, ScreeningPatientRecord
from app.schemas.eligibility import PatientClinicalContext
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

# Screening reads exactly the chart columns behind PatientClinicalContext plus the location
# columns, derived from the records so a field added there cannot silently go unread here.
_CHART_FIELDS = tuple(PatientClinicalContext.model_fields)
_LOCATION_FIELDS = tuple(PatientLocation.model_fields)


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

    async def list_for_screening(self) -> list[ScreeningPatientRecord]:
        """Every registry patient's chart and location, as separate records, by patient ID.

        A column projection: screening never needs the ORM entity, and the location is kept out
        of the chart record that reaches the AI provider.
        """
        rows = await self._session.execute(
            _screening_columns().order_by(SyntheticPatient.patient_id)
        )
        return [_screening_record(row) for row in rows]

    async def get_screening_record(self, patient_id: str) -> ScreeningPatientRecord | None:
        """One patient's chart and location, as separate records (see `list_for_screening`)."""
        row = (
            await self._session.execute(
                _screening_columns().where(SyntheticPatient.patient_id == patient_id)
            )
        ).one_or_none()
        return _screening_record(row) if row is not None else None


def _screening_columns() -> Select[*tuple[Any, ...]]:
    return select(
        SyntheticPatient.id,
        *(getattr(SyntheticPatient, field) for field in _CHART_FIELDS),
        *(getattr(SyntheticPatient, field) for field in _LOCATION_FIELDS),
    )


def _screening_record(row: Row[*tuple[Any, ...]]) -> ScreeningPatientRecord:
    return ScreeningPatientRecord(
        synthetic_patient_id=row.id,
        chart=PatientClinicalContext.model_validate(
            {field: getattr(row, field) for field in _CHART_FIELDS}
        ),
        location=PatientLocation.model_validate(
            {field: getattr(row, field) for field in _LOCATION_FIELDS}
        ),
    )
