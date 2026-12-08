"""MatchReviewService (US-4.2) against real Postgres: what a review references, and atomicity.

Each test runs in the conftest per-test transaction; `commit()` only releases a savepoint.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit_events import AUDIT_ACTION_MATCH_EVALUATED, AUDIT_ACTION_MATCH_REVIEWED
from app.core.exceptions import PermissionDeniedError
from app.models import AuditLog, MatchReview
from app.repositories import (
    AuditLogRepository,
    MatchReviewRepository,
    StudyRepository,
    SyntheticPatientRepository,
    TrialMatchRepository,
    verify_entry,
)
from app.schemas import (
    ActorContext,
    EligibilityEvaluateRequest,
    MatchReviewCreate,
    ReviewDecision,
    TrialMatchRead,
)
from app.services import EligibilityService, MatchReviewService
from evals.ctgov_fakes import ScriptedTransport
from evals.helpers import FEMALE_STUDY_NCT_ID, count_rows, seed_eligibility_fixtures
from evals.openai_fakes import ELIGIBLE_PAYLOAD, chat_completion_response, fake_reasoner

EVALUATOR = ActorContext(actor_id="coordinator-7", actor_role="COORDINATOR")
PHYSICIAN = ActorContext(actor_id="dr-synthetic", actor_role="PHYSICIAN")


class _FailingReviewAudit(AuditLogRepository):
    """Writes every entry except the review's, which fails as if the ledger were unavailable."""

    async def log_event(self, **fields: Any) -> AuditLog:
        if fields["action"] == AUDIT_ACTION_MATCH_REVIEWED:
            raise RuntimeError("ledger unavailable")
        return await super().log_event(**fields)


def _service(session: AsyncSession, audit: AuditLogRepository | None = None) -> MatchReviewService:
    return MatchReviewService(
        MatchReviewRepository(session),
        TrialMatchRepository(session),
        audit or AuditLogRepository(session),
    )


async def _evaluate(session: AsyncSession) -> TrialMatchRead:
    await seed_eligibility_fixtures(session)
    reasoner = fake_reasoner(ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD)))
    service = EligibilityService(
        SyntheticPatientRepository(session),
        StudyRepository(session),
        TrialMatchRepository(session),
        AuditLogRepository(session),
        reasoner,
    )
    match = await service.evaluate_pair(
        EligibilityEvaluateRequest(patient_id="SYNTH-PT-001", nct_id=FEMALE_STUDY_NCT_ID),
        EVALUATOR,
    )
    await session.commit()
    return match


def _request(match: TrialMatchRead, decision: ReviewDecision) -> MatchReviewCreate:
    return MatchReviewCreate(
        decision=decision, reason="Checked the cited clauses.", evaluated_at=match.evaluated_at
    )


async def _entries(session: AsyncSession, action: str) -> list[AuditLog]:
    return list(
        await session.scalars(
            select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.sequence)
        )
    )


async def test_a_review_references_the_evaluation_it_signed_and_audits_both_sides(
    db_session: AsyncSession,
) -> None:
    match = await _evaluate(db_session)
    (evaluated,) = await _entries(db_session, AUDIT_ACTION_MATCH_EVALUATED)

    review = await _service(db_session).review_match(
        match.id, _request(match, ReviewDecision.REJECTED), PHYSICIAN
    )

    stored = await db_session.get(MatchReview, review.id)
    assert stored is not None and stored.evaluated_audit_entry_id == evaluated.id
    (audited,) = await _entries(db_session, AUDIT_ACTION_MATCH_REVIEWED)
    assert (audited.actor_id, audited.actor_role, audited.entity_id) == (
        "dr-synthetic",
        "PHYSICIAN",
        f"SYNTH-PT-001:{FEMALE_STUDY_NCT_ID}",
    )
    assert audited.reason_for_change == "Checked the cited clauses."
    snapshot = audited.payload_snapshot
    # What the human decided, beside what the AI said: the verdict itself is never touched.
    assert (snapshot["review"]["decision"], snapshot["ai_overall_status"]) == (
        "REJECTED",
        "ELIGIBLE",
    )
    assert snapshot["evaluated_audit_entry_id"] == str(evaluated.id)
    assert verify_entry(audited)


async def test_a_review_whose_audit_fails_is_not_saved(db_session: AsyncSession) -> None:
    # The review and its audit entry share the caller's transaction: if the audit cannot be
    # written, rolling back that transaction must take the review with it.
    match = await _evaluate(db_session)
    service = _service(db_session, _FailingReviewAudit(db_session))

    with pytest.raises(RuntimeError, match="ledger unavailable"):
        async with db_session.begin_nested():
            await service.review_match(
                match.id, _request(match, ReviewDecision.ACCEPTED), PHYSICIAN
            )

    assert await count_rows(db_session, MatchReview) == 0
    assert await _entries(db_session, AUDIT_ACTION_MATCH_REVIEWED) == []


async def test_the_role_is_refused_before_the_match_is_looked_up(
    db_session: AsyncSession,
) -> None:
    # An unauthorised caller learns nothing, not even whether the match exists.
    recruiter = ActorContext(actor_id="recruiter-3", actor_role="RECRUITER")
    request = MatchReviewCreate(
        decision=ReviewDecision.ACCEPTED,
        reason="Checked.",
        evaluated_at="2026-12-08T09:00:00+00:00",  # type: ignore[arg-type]
    )

    with pytest.raises(PermissionDeniedError):
        await _service(db_session).review_match(uuid.uuid4(), request, recruiter)
