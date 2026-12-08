"""Idempotent persistence of the latest evaluation per (patient, study) pair (US-2.4), and the
batch reads and locks of cohort screening (US-3.3, per trial) and patient search (US-3.4, per
patient)."""

import uuid
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import Select, exists, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, defer, selectinload

from app.core.clock import utc_now
from app.models.study import Study
from app.models.synthetic_patient import SyntheticPatient
from app.models.trial_match import TrialMatch
from app.repositories.pagination import paginate
from app.schemas.eligibility import (
    EligibilityStatus,
    PatientClinicalContext,
    StudyEvaluationRecord,
    TrialMatchUpsertInput,
)

# Summary pages omit the rationale, clause list and evaluated criteria (several KB per row);
# raiseload makes accidental access fail loudly.
_SUMMARY_ONLY = [
    defer(TrialMatch.summary_rationale, raiseload=True),
    defer(TrialMatch.clause_evaluations, raiseload=True),
    defer(TrialMatch.evaluated_criteria, raiseload=True),
    defer(TrialMatch.evaluated_criteria_raw, raiseload=True),
]

# Arbitrary app-wide key for pg_advisory_xact_lock(key, hashtext(study)): serializes screenings
# of one trial, which would otherwise race to insert the same (patient, study) match row.
_SCREENING_LOCK_KEY = 72_002
# Likewise for patient search: serializes searches for one patient.
_PATIENT_SEARCH_LOCK_KEY = 72_003

# Natural keys and title for the DTOs; `updated_at` / `last_synced_at` feed `is_stale`.
_PATIENT_KEYS = (SyntheticPatient.patient_id, SyntheticPatient.updated_at)
_STUDY_KEYS = (Study.nct_id, Study.brief_title, Study.last_synced_at)
# A single-match detail also compares the current chart and trial facts with what was evaluated,
# so it loads exactly the columns behind PatientClinicalContext (which has no location) and
# StudyEvaluationRecord. Derived from the records, so adding a field there cannot silently leave
# it unloaded (and raising) here.
_PATIENT_CHART = tuple(
    getattr(SyntheticPatient, field) for field in PatientClinicalContext.model_fields
)
_STUDY_FACTS = tuple(getattr(Study, field) for field in StudyEvaluationRecord.model_fields)


def _with_parent_keys(
    stmt: Select[TrialMatch], *, with_current_inputs: bool = False
) -> Select[TrialMatch]:
    """Join the patient and study, loading only the columns the read DTOs need.

    Natural keys and title are exposed; the patient's `updated_at` and study's `last_synced_at`
    feed `is_stale`, and the latest review feeds `review_status` (one query per page).

    raiseload=True on every other parent column (clinical JSONB arrays, criteria text) and
    relationship (Study's lazy="selectin" sites) means a page never loads them, and any
    accidental access fails instead.
    """
    return (
        stmt.join(TrialMatch.synthetic_patient)
        .join(TrialMatch.study)
        .options(
            contains_eager(TrialMatch.synthetic_patient).load_only(
                *_PATIENT_KEYS, *(_PATIENT_CHART if with_current_inputs else ()), raiseload=True
            ),
            contains_eager(TrialMatch.study)
            .load_only(*_STUDY_KEYS, *(_STUDY_FACTS if with_current_inputs else ()), raiseload=True)
            .raiseload(Study.study_facilities),
            # Every match DTO reports review_status (US-4.2), derived from the latest review.
            selectinload(TrialMatch.latest_review),
        )
    )


def _apply_match_fields(match: TrialMatch, data: TrialMatchUpsertInput) -> None:
    # Field names match the columns; model_dump returns fresh lists/dicts, so nothing is shared
    # with the caller's record (or the audit snapshot built from it).
    for field, value in data.model_dump(exclude={"synthetic_patient_id", "study_id"}).items():
        setattr(match, field, value)


class TrialMatchRepository:
    """Persistence for `TrialMatch` rows; the caller owns the transaction."""

    def __init__(self, session: AsyncSession, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._session = session
        # Injected so tests can order timestamps deterministically instead of sleeping.
        self._clock = clock

    async def upsert_match(self, data: TrialMatchUpsertInput) -> tuple[TrialMatch, bool]:
        """Insert or overwrite the pair's row; returns it with patient and study keys loaded."""
        match = await self.get_by_patient_and_study(data.synthetic_patient_id, data.study_id)
        created = match is None
        if match is None:
            match = TrialMatch(
                synthetic_patient_id=data.synthetic_patient_id, study_id=data.study_id
            )
            self._session.add(match)
        else:
            # Bumped on every re-evaluation, even with an identical verdict: each one is an
            # audited event and moves the pair to the top of the match list.
            match.updated_at = self._clock()
        _apply_match_fields(match, data)
        await self._session.flush()
        if created:
            # A new row's relationships are unloaded (lazy="raise"); re-selecting it through the
            # eager joins fills them in on the same identity-map object.
            await self.get_by_patient_and_study(data.synthetic_patient_id, data.study_id)
        return match, created

    async def get_by_patient_and_study(
        self, synthetic_patient_id: uuid.UUID, study_id: uuid.UUID
    ) -> TrialMatch | None:
        return await self._session.scalar(
            _with_parent_keys(select(TrialMatch)).where(
                TrialMatch.synthetic_patient_id == synthetic_patient_id,
                TrialMatch.study_id == study_id,
            )
        )

    async def get_detail(self, match_id: uuid.UUID) -> TrialMatch | None:
        """One match with its full detail plus the patient's current chart and the study's
        current facts, for comparison with what was evaluated."""
        return await self._session.scalar(
            _with_parent_keys(select(TrialMatch), with_current_inputs=True).where(
                TrialMatch.id == match_id
            )
        )

    async def get_for_review(self, match_id: uuid.UUID) -> TrialMatch | None:
        """One match's summary and latest review, its row locked until this transaction ends.

        A review checks which evaluation it applies to and then writes; the lock makes a
        concurrent re-evaluation (an UPDATE of this row) wait until the review is committed.
        """
        return await self._session.scalar(
            _with_parent_keys(select(TrialMatch))
            .options(*_SUMMARY_ONLY)
            .where(TrialMatch.id == match_id)
            .with_for_update(of=TrialMatch)
        )

    async def exists(self, match_id: uuid.UUID) -> bool:
        return bool(await self._session.scalar(select(exists().where(TrialMatch.id == match_id))))

    async def list_matches(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        patient_id: str | None = None,
        nct_id: str | None = None,
        overall_status: EligibilityStatus | None = None,
    ) -> tuple[list[TrialMatch], int]:
        stmt = _with_parent_keys(select(TrialMatch)).options(*_SUMMARY_ONLY)
        if patient_id is not None:
            stmt = stmt.where(SyntheticPatient.patient_id == patient_id)
        if nct_id is not None:
            stmt = stmt.where(Study.nct_id == nct_id)
        if overall_status is not None:
            stmt = stmt.where(TrialMatch.overall_status == overall_status.value)
        return await paginate(
            self._session,
            stmt,
            TrialMatch.updated_at.desc(),
            TrialMatch.id.asc(),
            limit=limit,
            offset=offset,
        )

    async def lock_study_for_screening(self, study_id: uuid.UUID) -> None:
        """Hold the trial's screening lock until this transaction ends; a concurrent screening
        of the same trial waits instead of colliding on the unique pair."""
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:key, hashtext(:study_id))"),
            {"key": _SCREENING_LOCK_KEY, "study_id": str(study_id)},
        )

    async def list_for_study(self, study_id: uuid.UUID) -> list[TrialMatch]:
        """Every stored match for the trial, summary columns and input fingerprints only."""
        result = await self._session.scalars(
            _with_parent_keys(select(TrialMatch))
            .options(*_SUMMARY_ONLY)
            .where(TrialMatch.study_id == study_id)
            .order_by(SyntheticPatient.patient_id)
        )
        return list(result)

    async def lock_patient_for_search(self, synthetic_patient_id: uuid.UUID) -> None:
        """Hold the patient's search lock until this transaction ends; a concurrent search for the
        same patient waits, then reuses what the first one stored."""
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:key, hashtext(:patient_id))"),
            {"key": _PATIENT_SEARCH_LOCK_KEY, "patient_id": str(synthetic_patient_id)},
        )

    async def list_for_patient(self, synthetic_patient_id: uuid.UUID) -> list[TrialMatch]:
        """Every stored match for the patient, summary columns and input fingerprints only."""
        result = await self._session.scalars(
            _with_parent_keys(select(TrialMatch))
            .options(*_SUMMARY_ONLY)
            .where(TrialMatch.synthetic_patient_id == synthetic_patient_id)
            .order_by(Study.nct_id)
        )
        return list(result)
