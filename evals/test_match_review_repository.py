"""MatchReviewRepository (US-4.2) against real Postgres: append-only reviews and their history."""

import inspect
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MatchReview, TrialMatch
from app.repositories import (
    MatchReviewRepository,
    StudyRepository,
    SyntheticPatientRepository,
    TrialMatchRepository,
)
from app.schemas import MatchReviewInput, ReviewDecision, TrialMatchUpsertInput
from evals.helpers import (
    ALL_COMERS_STUDY_NCT_ID,
    FEMALE_STUDY_NCT_ID,
    count_rows,
    seed_eligibility_fixtures,
    stepping_clock,
)

EVALUATED_AT = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
REVIEWED_AT = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


async def _match(session: AsyncSession, nct_id: str = FEMALE_STUDY_NCT_ID) -> TrialMatch:
    patient = await SyntheticPatientRepository(session).get_by_patient_id("SYNTH-PT-001")
    study = await StudyRepository(session).get_by_nct_id(nct_id)
    assert patient is not None and study is not None
    match, _ = await TrialMatchRepository(session).upsert_match(
        TrialMatchUpsertInput(
            synthetic_patient_id=patient.id,
            study_id=study.id,
            prefilter_passed=True,
            overall_status="ELIGIBLE",
            model_reported_confidence=0.9,
            summary_rationale="Synthetic rationale.",
            llm_model="gpt-test-model",
            evaluated_at=EVALUATED_AT,
        )
    )
    return match


def _input(match: TrialMatch, **overrides: Any) -> MatchReviewInput:
    fields: dict[str, Any] = {
        "trial_match_id": match.id,
        "decision": ReviewDecision.ACCEPTED,
        "reason": "Checked against the cited clauses.",
        "reviewer_id": "dr-synthetic",
        "reviewer_role": "PHYSICIAN",
        "evaluated_at": EVALUATED_AT,
        "evaluated_audit_entry_id": None,
    }
    return MatchReviewInput(**(fields | overrides))


# --- Append-only contract ---------------------------------------------------------------------


def test_repository_exposes_only_append_and_read() -> None:
    public_methods = {
        name
        for name, member in inspect.getmembers(MatchReviewRepository, inspect.isfunction)
        if not name.startswith("_")
    }

    # Reviews are only ever added (US-4.2): a later review supersedes, it never edits.
    assert public_methods == {"add_review", "list_reviews"}


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE match_reviews SET decision = 'REJECTED' WHERE id = :id",
        "DELETE FROM match_reviews WHERE id = :id",
        "TRUNCATE match_reviews",
    ],
    ids=["update", "delete", "truncate"],
)
async def test_database_rejects_changing_written_reviews(
    db_session: AsyncSession, statement: str
) -> None:
    await seed_eligibility_fixtures(db_session)
    review = await MatchReviewRepository(db_session).add_review(_input(await _match(db_session)))
    await db_session.commit()
    params = {"id": review.id} if ":id" in statement else {}

    with pytest.raises(DBAPIError, match="append-only"):
        async with db_session.begin_nested():
            await db_session.execute(text(statement), params)

    stored = await db_session.execute(
        text("SELECT decision FROM match_reviews WHERE id = :id"), {"id": review.id}
    )
    assert stored.scalar_one() == "ACCEPTED"


# --- add_review -------------------------------------------------------------------------------


async def test_add_review_flushes_the_row_stamped_by_the_clock(db_session: AsyncSession) -> None:
    await seed_eligibility_fixtures(db_session)
    match = await _match(db_session)
    repository = MatchReviewRepository(db_session, clock=lambda: REVIEWED_AT)

    review = await repository.add_review(_input(match, decision=ReviewDecision.REJECTED))

    assert review.id is not None and review.sequence is not None
    assert (review.trial_match_id, review.decision, review.reviewed_at) == (
        match.id,
        "REJECTED",
        REVIEWED_AT,
    )
    assert review.evaluated_at == EVALUATED_AT
    assert await count_rows(db_session, MatchReview) == 1


async def test_add_review_makes_it_the_matchs_latest_review(db_session: AsyncSession) -> None:
    # The same session may already hold the match (one request reviews, then reads it back), so
    # the review must not leave a stale latest_review in the identity map.
    await seed_eligibility_fixtures(db_session)
    match = await _match(db_session)
    repository = MatchReviewRepository(db_session, clock=stepping_clock(REVIEWED_AT))
    assert match.latest_review is None

    await repository.add_review(_input(match))
    second = await repository.add_review(_input(match, decision=ReviewDecision.REJECTED))

    assert match.latest_review is second
    reloaded = await TrialMatchRepository(db_session).get_detail(match.id)
    assert reloaded is match
    assert match.latest_review is second


# --- list_reviews -----------------------------------------------------------------------------


async def test_list_reviews_is_one_matchs_history_newest_first(db_session: AsyncSession) -> None:
    await seed_eligibility_fixtures(db_session)
    match = await _match(db_session)
    other = await _match(db_session, ALL_COMERS_STUDY_NCT_ID)
    # Every review at the same instant: insertion order must still decide, never chance.
    repository = MatchReviewRepository(db_session, clock=lambda: REVIEWED_AT)
    written = [await repository.add_review(_input(match, reason=f"Review {n}.")) for n in range(3)]
    await repository.add_review(_input(other))

    first_page, total = await repository.list_reviews(match.id, limit=2, offset=0)
    second_page, _ = await repository.list_reviews(match.id, limit=2, offset=2)

    assert total == 3
    assert [r.id for r in first_page + second_page] == [r.id for r in reversed(written)]


async def test_reviews_of_earlier_evaluations_stay_in_the_history(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    match = await _match(db_session)
    repository = MatchReviewRepository(db_session, clock=stepping_clock(REVIEWED_AT))
    earlier = await repository.add_review(_input(match))
    later = await repository.add_review(
        _input(match, evaluated_at=EVALUATED_AT + timedelta(days=1))
    )

    reviews, total = await repository.list_reviews(match.id, limit=20, offset=0)

    assert total == 2
    assert [r.id for r in reviews] == [later.id, earlier.id]
