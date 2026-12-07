"""SyntheticPatientRepository (US-2.1) against real Postgres. All profiles are synthetic."""

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SyntheticPatient
from app.repositories import SyntheticPatientRepository
from app.schemas import SyntheticPatientUpsertInput
from evals.helpers import count_rows


def _input(patient_id: str = "SYNTH-PT-900", **overrides: Any) -> SyntheticPatientUpsertInput:
    fields: dict[str, Any] = {
        "patient_id": patient_id,
        "age_years": 54,
        "sex": "FEMALE",
        "conditions": [{"display": "Breast cancer", "code": "C50.911"}],
        "biomarkers": [{"name": "HER2", "result": "POSITIVE"}],
        "lab_results": [{"name": "Hemoglobin", "value": 13.1, "unit": "g/dL"}],
        "medications": ["trastuzumab"],
        "ecog_performance_status": 0,
        "city": "Boston",
        "state": "MA",
        "zip_code": "02115",
        "latitude": 42.3376,
        "longitude": -71.1046,
    }
    return SyntheticPatientUpsertInput.model_validate(fields | overrides)


async def test_upsert_creates_patient_with_utc_timestamps(db_session: AsyncSession) -> None:
    before = datetime.now(UTC)

    patient, created = await SyntheticPatientRepository(db_session).upsert_patient(_input())

    assert created is True
    assert patient.id is not None
    assert patient.conditions == [{"display": "Breast cancer", "code": "C50.911"}]
    assert patient.created_at >= before
    assert patient.updated_at.utcoffset() is not None
    assert await count_rows(db_session, SyntheticPatient) == 1


async def test_reupsert_updates_in_place_and_advances_updated_at(db_session: AsyncSession) -> None:
    repository = SyntheticPatientRepository(db_session)
    original, _ = await repository.upsert_patient(_input())
    await db_session.commit()
    original_id, created_at, first_updated_at = (
        original.id,
        original.created_at,
        original.updated_at,
    )

    updated, created = await repository.upsert_patient(
        _input(age_years=55, ecog_performance_status=1, medications=[])
    )

    assert created is False
    assert updated.id == original_id
    assert (updated.age_years, updated.ecog_performance_status, updated.medications) == (55, 1, [])
    assert updated.created_at == created_at
    assert updated.updated_at > first_updated_at
    assert await count_rows(db_session, SyntheticPatient) == 1


async def test_get_by_patient_id_returns_none_when_missing(db_session: AsyncSession) -> None:
    assert await SyntheticPatientRepository(db_session).get_by_patient_id("SYNTH-PT-404") is None


async def test_list_orders_by_updated_at_desc_then_patient_id(db_session: AsyncSession) -> None:
    repository = SyntheticPatientRepository(db_session)
    patients = [
        (await repository.upsert_patient(_input(pid)))[0]
        for pid in ("SYNTH-PT-B", "SYNTH-PT-A", "SYNTH-PT-C")
    ]
    tie = datetime(2026, 1, 1, tzinfo=UTC)
    patients[0].updated_at = tie
    patients[1].updated_at = tie  # same instant: patient_id must break the tie
    patients[2].updated_at = datetime(2026, 2, 1, tzinfo=UTC)
    await db_session.commit()

    page, total = await repository.list_patients(limit=10, offset=0)
    second_page, _ = await repository.list_patients(limit=1, offset=1)

    assert total == 3
    assert [p.patient_id for p in page] == ["SYNTH-PT-C", "SYNTH-PT-A", "SYNTH-PT-B"]
    assert [p.patient_id for p in second_page] == ["SYNTH-PT-A"]


# --- reserve_next_patient_number --------------------------------------------------------------


async def test_reserve_next_patient_number_starts_at_one(db_session: AsyncSession) -> None:
    assert await SyntheticPatientRepository(db_session).reserve_next_patient_number() == 1


async def test_reserve_next_patient_number_follows_highest_numeric_id(
    db_session: AsyncSession,
) -> None:
    repository = SyntheticPatientRepository(db_session)
    for pid in ("SYNTH-PT-007", "SYNTH-PT-042", "SYNTH-PT-ALPHA", "SYNTH-PT-9X"):
        await repository.upsert_patient(_input(pid))

    # Numeric value, not text order ("042" > "007"), and non-numeric IDs are ignored.
    assert await repository.reserve_next_patient_number() == 43


async def test_reserve_holds_a_transaction_scoped_advisory_lock(db_session: AsyncSession) -> None:
    # Without the lock, concurrent generate calls could compute the same start number.
    await SyntheticPatientRepository(db_session).reserve_next_patient_number()

    held = await db_session.scalar(
        text(
            "SELECT count(*) FROM pg_locks "
            "WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted"
        )
    )
    assert held == 1


CLINICAL_ARRAYS = ("conditions", "biomarkers", "lab_results", "medications")


async def test_list_patients_does_not_load_clinical_arrays(db_session: AsyncSession) -> None:
    await SyntheticPatientRepository(db_session).upsert_patient(_input())
    await db_session.commit()
    db_session.expunge_all()  # drop the upsert's fully loaded instance

    [patient], _ = await SyntheticPatientRepository(db_session).list_patients(limit=10, offset=0)

    # Summaries never expose these JSONB arrays; a directory page must not parse them per row.
    assert set(CLINICAL_ARRAYS) <= sa_inspect(patient).unloaded
    with pytest.raises(InvalidRequestError):
        _ = patient.conditions


async def test_detail_read_after_a_list_still_loads_clinical_arrays(
    db_session: AsyncSession,
) -> None:
    # Router tests share one session across requests; a list page must not leave a deferred
    # (raiseload) instance in the identity map that breaks a later detail read.
    repository = SyntheticPatientRepository(db_session)
    await repository.upsert_patient(_input())
    await db_session.commit()
    db_session.expunge_all()
    await repository.list_patients(limit=10, offset=0)

    patient = await repository.get_by_patient_id("SYNTH-PT-900")

    assert patient is not None
    assert patient.conditions == [{"display": "Breast cancer", "code": "C50.911"}]


async def test_list_for_screening_keeps_the_location_out_of_the_chart(
    db_session: AsyncSession,
) -> None:
    repository = SyntheticPatientRepository(db_session)
    await repository.upsert_patient(_input("SYNTH-PT-902"))
    await repository.upsert_patient(_input("SYNTH-PT-901", zip_code=None, latitude=None))

    records = await repository.list_for_screening()

    assert [r.chart.patient_id for r in records] == ["SYNTH-PT-901", "SYNTH-PT-902"]
    second = records[1]
    assert second.chart.biomarkers[0].name == "HER2"
    assert (second.location.zip_code, second.location.latitude) == ("02115", 42.3376)
    # The chart record is what reaches the AI provider: it must carry no location at all.
    assert "02115" not in second.chart.model_dump_json()
    assert "42.3376" not in second.chart.model_dump_json()
    assert (records[0].location.zip_code, records[0].location.latitude) == (None, None)


async def test_get_screening_record_reads_one_patient_with_location_kept_apart(
    db_session: AsyncSession,
) -> None:
    repository = SyntheticPatientRepository(db_session)
    await repository.upsert_patient(_input("SYNTH-PT-902"))

    record = await repository.get_screening_record("SYNTH-PT-902")

    assert record is not None
    assert (record.chart.patient_id, record.location.zip_code) == ("SYNTH-PT-902", "02115")
    assert "02115" not in record.chart.model_dump_json()
    assert await repository.get_screening_record("SYNTH-PT-903") is None
