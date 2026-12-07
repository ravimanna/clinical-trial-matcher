"""Patient search rules (US-3.4). Pure: no I/O, no ORM, no LLM SDK.

The candidate trials arrive from US-3.1's retrieval, so the hard rules (`evaluate_prefilter()`,
decision D-1) have already excluded every trial they will exclude. Here nothing more is removed:

1. Reuse. A stored result decides a trial only under the batch reuse rule shared with cohort
   screening (`is_reusable()`): same chart and trial, current reasoning contract and model.
2. Cap. The rest are evaluated most relevant first; the caller counts any beyond the cap as not
   yet evaluated (D-4, D-13).
3. Order. Results sort by verdict, missing workup, then relevance; never by model confidence.
"""

from collections.abc import Mapping, Sequence

from app.domain.cohort_screening import is_reusable
from app.domain.input_fingerprint import record_sha256
from app.schemas.candidate_trial import CandidateTrialRead
from app.schemas.cohort_screening import ExistingMatchRecord
from app.schemas.eligibility import EligibilityStatus, PatientClinicalContext, StudyEvaluationRecord
from app.schemas.patient_search import PatientSearchPlan, PatientSearchResult

_VERDICT_RANK = {EligibilityStatus.ELIGIBLE: 0, EligibilityStatus.POTENTIALLY_ELIGIBLE: 1}


def plan_search(
    candidates: Sequence[CandidateTrialRead],
    studies: Mapping[str, StudyEvaluationRecord],
    existing: Mapping[str, ExistingMatchRecord],
    patient: PatientClinicalContext,
    *,
    current_model: str | None,
) -> PatientSearchPlan:
    """Sort every candidate trial into reused or pending, keeping the relevance order."""
    patient_sha256 = record_sha256(patient)
    reused: list[ExistingMatchRecord] = []
    pending: list[str] = []
    for candidate in candidates:
        match = existing.get(candidate.nct_id)
        if match is not None and is_reusable(
            match,
            patient_sha256=patient_sha256,
            study_sha256=record_sha256(studies[candidate.nct_id]),
            current_model=current_model,
        ):
            reused.append(match)
        else:
            pending.append(candidate.nct_id)
    return PatientSearchPlan(reused=reused, pending_nct_ids=pending)


def result_order(results: Sequence[PatientSearchResult]) -> list[PatientSearchResult]:
    """Verdict, then fewest missing-workup flags, then relevance rank, then NCT ID.

    Never the model's self-reported confidence: it is uncalibrated (US-2.3). Relevance is only a
    tie-breaker between equally supported verdicts.
    """
    return sorted(results, key=_result_key)


def _result_key(result: PatientSearchResult) -> tuple[int, int, int, str]:
    return (
        _VERDICT_RANK[result.overall_status],
        len(result.missing_information_flags),
        result.relevance_rank,
        result.nct_id,
    )
