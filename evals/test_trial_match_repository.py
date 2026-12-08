"""TrialMatchRepository (US-2.4) against real Postgres, inside the per-test transaction."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Study, SyntheticPatient, TrialMatch
from app.repositories import (
    MatchReviewRepository,
    StudyRepository,
    SyntheticPatientRepository,
    TrialMatchRepository,
)
from app.schemas import EligibilityStatus, MatchReviewInput, ReviewDecision, TrialMatchUpsertInput
from evals.helpers import (
    ALL_COMERS_STUDY_NCT_ID,
    FEMALE_STUDY_NCT_ID,
    count_rows,
    seed_eligibility_fixtures,
    stepping_clock,
)


async def _parents(session: AsyncSession, patient_id: str, nct_id: str) -> tuple[Any, Any]:
    patient = await SyntheticPatientRepository(session).get_by_patient_id(patient_id)
    study = await StudyRepository(session).get_by_nct_id(nct_id)
    assert patient is not None and study is not None
    return patient, study


def _input(patient: SyntheticPatient, study: Study, **overrides: Any) -> TrialMatchUpsertInput:
    fields: dict[str, Any] = {
        "synthetic_patient_id": patient.id,
        "study_id": study.id,
        "prefilter_passed": True,
        "overall_status": "ELIGIBLE",
        "model_reported_confidence": 0.9,
        "summary_rationale": "Synthetic rationale.",
        "clause_evaluations": [{"clause_type": "INCLUSION", "status": "SATISFIED"}],
        "llm_model": "gpt-test-model",
        "evaluated_at": datetime.now(UTC),
    }
    return TrialMatchUpsertInput(**(fields | overrides))


async def _upsert(
    session: AsyncSession,
    patient_id: str,
    nct_id: str,
    *,
    clock: Callable[[], datetime] | None = None,
    **overrides: Any,
) -> tuple[TrialMatch, bool]:
    patient, study = await _parents(session, patient_id, nct_id)
    repository = TrialMatchRepository(session, **({"clock": clock} if clock else {}))
    return await repository.upsert_match(_input(patient, study, **overrides))


# --- upsert_match -----------------------------------------------------------------------------


async def test_upsert_creates_row_with_parent_keys_loaded(db_session: AsyncSession) -> None:
    await seed_eligibility_fixtures(db_session)

    match, created = await _upsert(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)

    assert created is True
    # lazy="raise" relationships are populated by the repository, not lazily loaded.
    assert match.synthetic_patient.patient_id == "SYNTH-PT-001"
    assert match.study.nct_id == FEMALE_STUDY_NCT_ID
    assert await count_rows(db_session, TrialMatch) == 1


async def test_reevaluation_overwrites_the_same_row_and_bumps_updated_at(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    first, _ = await _upsert(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)
    first_id, first_updated_at = first.id, first.updated_at
    await db_session.commit()
    reevaluated_at = first_updated_at + timedelta(minutes=1)

    second, created = await _upsert(
        db_session,
        "SYNTH-PT-001",
        FEMALE_STUDY_NCT_ID,
        clock=lambda: reevaluated_at,
        overall_status="POTENTIALLY_ELIGIBLE",
        missing_information_flags=["LVEF / Echocardiogram"],
    )

    assert created is False
    assert second.id == first_id
    assert second.updated_at == reevaluated_at > first_updated_at
    assert second.overall_status == "POTENTIALLY_ELIGIBLE"
    assert second.missing_information_flags == ["LVEF / Echocardiogram"]
    assert await count_rows(db_session, TrialMatch) == 1


# --- list_matches -----------------------------------------------------------------------------


async def _seed_three_matches(session: AsyncSession) -> None:
    await seed_eligibility_fixtures(session)
    await _upsert(session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)
    await _upsert(
        session, "SYNTH-PT-002", FEMALE_STUDY_NCT_ID, overall_status="POTENTIALLY_ELIGIBLE"
    )
    await _upsert(session, "SYNTH-PT-001", ALL_COMERS_STUDY_NCT_ID, overall_status="INELIGIBLE")
    await session.commit()


@pytest.mark.parametrize(
    ("filters", "expected_total"),
    [
        ({}, 3),
        ({"patient_id": "SYNTH-PT-001"}, 2),
        ({"nct_id": FEMALE_STUDY_NCT_ID}, 2),
        ({"overall_status": EligibilityStatus.INELIGIBLE}, 1),
        ({"patient_id": "SYNTH-PT-001", "nct_id": FEMALE_STUDY_NCT_ID}, 1),
        ({"patient_id": "SYNTH-PT-999"}, 0),
    ],
)
async def test_list_filters_and_counts_from_the_filtered_query(
    db_session: AsyncSession, filters: dict[str, Any], expected_total: int
) -> None:
    await _seed_three_matches(db_session)

    items, total = await TrialMatchRepository(db_session).list_matches(**filters)

    assert total == expected_total == len(items)


async def test_list_pages_are_ordered_newest_first_without_repeats(
    db_session: AsyncSession,
) -> None:
    await _seed_three_matches(db_session)
    repository = TrialMatchRepository(db_session)

    pages = [(await repository.list_matches(limit=2, offset=o))[0] for o in (0, 2)]

    ids = [match.id for page in pages for match in page]
    assert [len(page) for page in pages] == [2, 1]
    assert len(set(ids)) == 3
    stamps = [match.updated_at for page in pages for match in page]
    assert stamps == sorted(stamps, reverse=True)


async def test_list_never_loads_bulky_columns_or_parent_collections(
    db_session: AsyncSession,
) -> None:
    await _seed_three_matches(db_session)
    db_session.expunge_all()  # fresh objects, so nothing is already loaded from the arrangement

    items, _ = await TrialMatchRepository(db_session).list_matches()
    match = items[0]

    assert match.synthetic_patient.patient_id.startswith("SYNTH-PT-")
    assert match.study.brief_title
    for access in (
        lambda: match.clause_evaluations,
        lambda: match.summary_rationale,
        lambda: match.evaluated_criteria,
        lambda: match.evaluated_criteria_raw,
        lambda: match.synthetic_patient.lab_results,
        lambda: match.study.eligibility_criteria_raw,
        lambda: match.study.study_facilities,
    ):
        with pytest.raises(InvalidRequestError):
            access()


async def test_list_for_study_returns_that_trials_matches_with_their_fingerprints(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    female = await _parents(db_session, "SYNTH-PT-002", FEMALE_STUDY_NCT_ID)
    other = await _parents(db_session, "SYNTH-PT-001", ALL_COMERS_STUDY_NCT_ID)
    first = await _parents(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)
    repository = TrialMatchRepository(db_session)
    for patient, study in (female, other, first):
        await repository.upsert_match(_input(patient, study, evaluated_patient_sha256="p" * 64))
    await db_session.commit()
    db_session.expunge_all()

    matches = await repository.list_for_study(first[1].id)

    assert [m.synthetic_patient.patient_id for m in matches] == ["SYNTH-PT-001", "SYNTH-PT-002"]
    assert {m.evaluated_patient_sha256 for m in matches} == {"p" * 64}
    with pytest.raises(InvalidRequestError):
        _ = matches[0].clause_evaluations  # summary columns only


async def test_lock_study_for_screening_holds_a_transaction_scoped_lock(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    _, study = await _parents(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)

    await TrialMatchRepository(db_session).lock_study_for_screening(study.id)

    held = await db_session.scalar(
        text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 72002 "
            "AND objid = hashtext(:study_id)::oid AND pid = pg_backend_pid()"
        ),
        {"study_id": str(study.id)},
    )
    assert held == 1


async def test_list_for_patient_returns_that_patients_matches_with_their_fingerprints(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    other = await _parents(db_session, "SYNTH-PT-002", FEMALE_STUDY_NCT_ID)
    second = await _parents(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)
    first = await _parents(db_session, "SYNTH-PT-001", ALL_COMERS_STUDY_NCT_ID)
    repository = TrialMatchRepository(db_session)
    for patient, study in (other, second, first):
        await repository.upsert_match(_input(patient, study, evaluated_study_sha256="s" * 64))
    await db_session.commit()
    db_session.expunge_all()

    matches = await repository.list_for_patient(first[0].id)

    assert [m.study.nct_id for m in matches] == [FEMALE_STUDY_NCT_ID, ALL_COMERS_STUDY_NCT_ID]
    assert {m.evaluated_study_sha256 for m in matches} == {"s" * 64}
    with pytest.raises(InvalidRequestError):
        _ = matches[0].clause_evaluations  # summary columns only


async def test_lock_patient_for_search_holds_a_transaction_scoped_lock(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    patient, _ = await _parents(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)

    await TrialMatchRepository(db_session).lock_patient_for_search(patient.id)

    held = await db_session.scalar(
        text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 72003 "
            "AND objid = hashtext(:patient_id)::oid AND pid = pg_backend_pid()"
        ),
        {"patient_id": str(patient.id)},
    )
    assert held == 1


# --- latest_review (US-4.2) -------------------------------------------------------------------


async def test_every_match_read_loads_its_latest_review(db_session: AsyncSession) -> None:
    # review_status is derived from it on every surface; lazy="raise" would fail the read.
    await _seed_three_matches(db_session)
    match, _ = await _upsert(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)
    reviews = MatchReviewRepository(db_session, clock=stepping_clock(datetime.now(UTC)))
    for decision in (ReviewDecision.REJECTED, ReviewDecision.ACCEPTED):
        await reviews.add_review(
            MatchReviewInput(
                trial_match_id=match.id,
                decision=decision,
                reason="Checked.",
                reviewer_id="dr-synthetic",
                reviewer_role="PHYSICIAN",
                evaluated_at=match.evaluated_at,
                evaluated_audit_entry_id=None,
            )
        )
    await db_session.commit()
    db_session.expunge_all()  # a fresh identity map: only the queries' own eager loads count
    repository = TrialMatchRepository(db_session)
    study_id, patient_id = match.study_id, match.synthetic_patient_id

    detail = await repository.get_detail(match.id)
    listed, _ = await repository.list_matches(limit=20, offset=0)
    for_study = await repository.list_for_study(study_id)
    for_patient = await repository.list_for_patient(patient_id)

    assert detail is not None and detail.latest_review is not None
    assert detail.latest_review.decision == "ACCEPTED"
    reviewed = {m.id: m.latest_review for m in [*listed, *for_study, *for_patient]}
    assert {mid: r.decision if r else None for mid, r in reviewed.items()} == {
        m.id: ("ACCEPTED" if m.id == match.id else None) for m in listed
    }


async def test_get_for_review_locks_the_match_row(db_session: AsyncSession) -> None:
    # A review checks the evaluation it applies to, then writes: a concurrent re-evaluation must
    # wait, or the review could sign a verdict the match no longer holds.
    await seed_eligibility_fixtures(db_session)
    match, _ = await _upsert(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)
    await db_session.commit()

    locked = await TrialMatchRepository(db_session).get_for_review(match.id)

    assert locked is match
    assert match.latest_review is None
    held = await db_session.scalar(
        text(
            "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation "
            "WHERE c.relname = 'trial_matches' AND l.mode = 'RowShareLock' "
            "AND l.pid = pg_backend_pid()"
        )
    )
    assert held == 1


async def test_review_lookups_report_unknown_matches(db_session: AsyncSession) -> None:
    await seed_eligibility_fixtures(db_session)
    match, _ = await _upsert(db_session, "SYNTH-PT-001", FEMALE_STUDY_NCT_ID)
    repository = TrialMatchRepository(db_session)
    unknown = uuid.uuid4()

    assert await repository.get_for_review(unknown) is None
    assert (await repository.exists(match.id), await repository.exists(unknown)) == (True, False)
