"""Patient search rules (US-3.4): pure functions over schema records, no database."""

import uuid
from datetime import UTC, datetime, timedelta

from app.domain.input_fingerprint import record_sha256
from app.domain.patient_search import plan_search, result_order
from app.schemas.candidate_trial import CandidateTrialRead
from app.schemas.cohort_screening import CandidateSource, ExistingMatchRecord
from app.schemas.eligibility import (
    REASONING_CONTRACT_VERSION,
    EligibilityStatus,
    PatientClinicalContext,
    ReviewStatus,
    StudyEvaluationRecord,
    TrialMatchSummaryRead,
)
from app.schemas.patient_search import PatientSearchResult
from app.schemas.study_site import NearestSiteStatus

EVALUATED_AT = datetime(2026, 12, 1, tzinfo=UTC)
PATIENT = PatientClinicalContext(patient_id="SYNTH-PT-001", age_years=54, sex="FEMALE")


def _study(nct_id: str) -> StudyEvaluationRecord:
    return StudyEvaluationRecord(
        nct_id=nct_id,
        brief_title=f"Synthetic Study {nct_id}",
        overall_status="RECRUITING",
        eligibility_criteria_raw="Inclusion Criteria:\n* HER2-positive breast cancer",
        sex="ALL",
    )


def _candidate(nct_id: str) -> CandidateTrialRead:
    return CandidateTrialRead(nct_id=nct_id, brief_title=nct_id, is_ranked=True, similarity=0.9)


def _existing(study: StudyEvaluationRecord, *, patient_sha256: str) -> ExistingMatchRecord:
    before = EVALUATED_AT - timedelta(days=1)
    summary = TrialMatchSummaryRead.model_validate(
        {
            "id": uuid.uuid4(),
            "synthetic_patient": {"patient_id": PATIENT.patient_id, "updated_at": before},
            "study": {
                "nct_id": study.nct_id,
                "brief_title": study.brief_title,
                "last_synced_at": before,
            },
            "prefilter_passed": True,
            "overall_status": "ELIGIBLE",
            "model_reported_confidence": 0.9,
            "llm_model": "gpt-test-model",
            "force_llm": False,
            "evaluated_at": EVALUATED_AT,
            "updated_at": EVALUATED_AT,
        }
    )
    return ExistingMatchRecord(
        summary=summary,
        evaluated_patient_sha256=patient_sha256,
        evaluated_study_sha256=record_sha256(study),
        reasoning_version=REASONING_CONTRACT_VERSION,
    )


def test_plan_reuses_current_matches_and_keeps_the_rest_in_relevance_order() -> None:
    order = ["NCT09990003", "NCT09990001", "NCT09990004", "NCT09990002"]
    studies = {nct_id: _study(nct_id) for nct_id in order}
    existing = {
        "NCT09990001": _existing(studies["NCT09990001"], patient_sha256=record_sha256(PATIENT)),
        # Judged another chart version: re-evaluated, not reused.
        "NCT09990004": _existing(studies["NCT09990004"], patient_sha256="0" * 64),
    }

    plan = plan_search(
        [_candidate(nct_id) for nct_id in order],
        studies,
        existing,
        PATIENT,
        current_model="gpt-test-model",
    )

    assert [match.summary.nct_id for match in plan.reused] == ["NCT09990001"]
    assert plan.pending_nct_ids == ["NCT09990003", "NCT09990004", "NCT09990002"]


def _result(nct_id: str, status: EligibilityStatus, flags: int, rank: int) -> PatientSearchResult:
    return PatientSearchResult(
        match_id=uuid.uuid4(),
        nct_id=nct_id,
        study_brief_title=nct_id,
        overall_status=status,
        missing_information_flags=[f"flag {n}" for n in range(flags)],
        evaluated_at=EVALUATED_AT,
        is_stale=False,
        review_status=ReviewStatus.PENDING_REVIEW,
        source=CandidateSource.EVALUATED,
        relevance_rank=rank,
        similarity=None,
        nearest_site_status=NearestSiteStatus.NONE_WITHIN_RADIUS,
        sites_distance_unknown_count=0,
    )


def test_results_order_by_verdict_then_missing_workup_then_relevance_then_id() -> None:
    eligible, potential = EligibilityStatus.ELIGIBLE, EligibilityStatus.POTENTIALLY_ELIGIBLE
    results = [
        _result("NCT09990001", potential, flags=0, rank=1),
        _result("NCT09990002", eligible, flags=1, rank=2),
        _result("NCT09990003", eligible, flags=0, rank=5),
        _result("NCT09990004", eligible, flags=0, rank=3),
        _result("NCT09990006", eligible, flags=0, rank=4),
        _result("NCT09990005", eligible, flags=0, rank=4),
    ]

    assert [r.nct_id for r in result_order(results)] == [
        "NCT09990004",
        "NCT09990005",
        "NCT09990006",
        "NCT09990003",
        "NCT09990002",
        "NCT09990001",
    ]
