"""Cohort screening rules (US-3.3): pure functions over schema records, no database."""

import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from app.domain.cohort_screening import (
    cosine_distance,
    is_reusable,
    nearest_site,
    order_for_evaluation,
    plan_screening,
    shortlist_order,
)
from app.domain.input_fingerprint import record_sha256
from app.schemas.cohort_screening import (
    CandidateSource,
    ExistingMatchRecord,
    NearestSiteStatus,
    PatientLocation,
    ScreeningPatientRecord,
    ShortlistEntry,
)
from app.schemas.eligibility import (
    REASONING_CONTRACT_VERSION,
    EligibilityStatus,
    PatientClinicalContext,
    PreFilterExclusionReason,
    ReviewStatus,
    StudyEvaluationRecord,
    TrialMatchSummaryRead,
)
from app.schemas.study_site import DistanceStatus, NearbySites, StudySiteRead

EVALUATED_AT = datetime(2026, 12, 1, tzinfo=UTC)
STUDY = StudyEvaluationRecord(
    nct_id="NCT09990001",
    brief_title="Synthetic Study",
    overall_status="RECRUITING",
    eligibility_criteria_raw="Inclusion Criteria:\n* HER2-positive breast cancer",
    sex="FEMALE",
    min_age_years=18,
    max_age_years=75,
)


def _patient(patient_id: str, **chart: Any) -> ScreeningPatientRecord:
    return ScreeningPatientRecord(
        synthetic_patient_id=uuid.uuid4(),
        chart=PatientClinicalContext(
            patient_id=patient_id, **({"age_years": 50, "sex": "FEMALE"} | chart)
        ),
        location=PatientLocation(),
    )


def _existing(
    patient: ScreeningPatientRecord,
    *,
    stale: bool = False,
    patient_sha256: str | None = None,
    study_sha256: str | None = None,
    llm_model: str | None = "gpt-test-model",
    reasoning_version: str | None = REASONING_CONTRACT_VERSION,
) -> ExistingMatchRecord:
    changed_at = EVALUATED_AT + (timedelta(days=1) if stale else -timedelta(days=1))
    summary = TrialMatchSummaryRead.model_validate(
        {
            "id": uuid.uuid4(),
            "synthetic_patient": {"patient_id": patient.chart.patient_id, "updated_at": changed_at},
            "study": {
                "nct_id": STUDY.nct_id,
                "brief_title": STUDY.brief_title,
                "last_synced_at": changed_at,
            },
            "prefilter_passed": True,
            "overall_status": "ELIGIBLE",
            "model_reported_confidence": 0.9,
            "llm_model": llm_model,
            "force_llm": False,
            "evaluated_at": EVALUATED_AT,
            "updated_at": EVALUATED_AT,
        }
    )
    return ExistingMatchRecord(
        summary=summary,
        evaluated_patient_sha256=patient_sha256 or record_sha256(patient.chart),
        evaluated_study_sha256=study_sha256 or record_sha256(STUDY),
        reasoning_version=reasoning_version,
    )


# --- Reuse --------------------------------------------------------------------------------------


def _current(
    patient: ScreeningPatientRecord, model: str | None = "gpt-test-model"
) -> dict[str, Any]:
    return {
        "patient_sha256": record_sha256(patient.chart),
        "study_sha256": record_sha256(STUDY),
        "current_model": model,
    }


def test_reuse_requires_a_fresh_match_that_judged_todays_chart_and_trial() -> None:
    patient = _patient("SYNTH-PT-001")
    current = _current(patient)

    assert is_reusable(_existing(patient), **current)
    assert not is_reusable(_existing(patient, stale=True), **current)
    assert not is_reusable(_existing(patient, patient_sha256="other-chart"), **current)
    assert not is_reusable(_existing(patient, study_sha256="other-trial"), **current)


def test_ai_verdict_from_an_earlier_reasoning_version_is_never_reused() -> None:
    patient = _patient("SYNTH-PT-001")
    current = _current(patient)

    assert not is_reusable(_existing(patient, reasoning_version=None), **current)
    assert not is_reusable(_existing(patient, reasoning_version="1"), **current)
    assert not is_reusable(_existing(patient, reasoning_version="2"), **current)
    # A hard-rule-only verdict involved no model reasoning, so it has no version to be outdated.
    assert is_reusable(_existing(patient, llm_model=None, reasoning_version=None), **current)


def test_ai_verdict_from_another_model_is_never_reused() -> None:
    patient = _patient("SYNTH-PT-001")

    assert not is_reusable(
        _existing(patient, llm_model="gpt-4o-mini"), **_current(patient, "gpt-4o")
    )
    assert is_reusable(_existing(patient, llm_model="gpt-4o"), **_current(patient, "gpt-4o"))
    # Hard-rule-only verdicts used no model, so a model switch leaves them current.
    assert is_reusable(
        _existing(patient, llm_model=None, reasoning_version=None), **_current(patient, "gpt-4o")
    )


def test_with_no_model_configured_a_current_ai_verdict_is_still_reused() -> None:
    # Re-evaluating it would need the model that is not there (D-9: degrade, do not fail).
    patient = _patient("SYNTH-PT-001")

    assert is_reusable(_existing(patient, llm_model="gpt-4o-mini"), **_current(patient, None))
    assert not is_reusable(_existing(patient, reasoning_version="1"), **_current(patient, None))


def test_match_without_recorded_fingerprints_is_never_reused() -> None:
    patient = _patient("SYNTH-PT-001")
    legacy = _existing(patient).model_copy(
        update={"evaluated_patient_sha256": None, "evaluated_study_sha256": None}
    )

    assert not is_reusable(legacy, **_current(patient))


# --- Planning: only the hard rules exclude --------------------------------------------------------


def test_plan_excludes_on_recorded_facts_only_and_keeps_missing_demographics() -> None:
    patients = [
        _patient("SYNTH-PT-003", sex="MALE"),
        _patient("SYNTH-PT-002", age_years=80),
        _patient("SYNTH-PT-001"),
        _patient("SYNTH-PT-004", age_years=None),
        _patient("SYNTH-PT-005", sex=None),
    ]

    plan = plan_screening(STUDY, patients, existing={}, current_model="gpt-test-model")

    assert plan.excluded_patient_ids == ["SYNTH-PT-002", "SYNTH-PT-003"]
    assert plan.excluded_by_reason == {
        PreFilterExclusionReason.AGE_ABOVE_MAXIMUM: 1,
        PreFilterExclusionReason.SEX_MISMATCH: 1,
    }
    assert plan.pending_patient_ids == ["SYNTH-PT-001", "SYNTH-PT-004", "SYNTH-PT-005"]
    assert plan.reused == []


def test_plan_counts_every_reason_a_patient_fails() -> None:
    plan = plan_screening(
        STUDY,
        [_patient("SYNTH-PT-001", sex="MALE", age_years=90)],
        {},
        current_model="gpt-test-model",
    )

    assert plan.excluded_patient_ids == ["SYNTH-PT-001"]
    assert plan.excluded_by_reason == {
        PreFilterExclusionReason.AGE_ABOVE_MAXIMUM: 1,
        PreFilterExclusionReason.SEX_MISMATCH: 1,
    }


def test_plan_reuses_current_matches_and_re_evaluates_the_rest() -> None:
    fresh, stale, changed = (_patient(f"SYNTH-PT-00{n}") for n in (1, 2, 3))
    existing = {
        "SYNTH-PT-001": _existing(fresh),
        "SYNTH-PT-002": _existing(stale, stale=True),
        "SYNTH-PT-003": _existing(changed, patient_sha256="an-earlier-chart"),
    }

    plan = plan_screening(STUDY, [fresh, stale, changed], existing, current_model="gpt-test-model")

    assert [match.summary.patient_id for match in plan.reused] == ["SYNTH-PT-001"]
    assert plan.pending_patient_ids == ["SYNTH-PT-002", "SYNTH-PT-003"]


def test_a_now_excluded_patient_is_excluded_even_with_a_stored_match() -> None:
    patient = _patient("SYNTH-PT-001", sex="MALE")

    plan = plan_screening(
        STUDY, [patient], {"SYNTH-PT-001": _existing(patient)}, current_model="gpt-test-model"
    )

    assert (plan.excluded_patient_ids, plan.reused) == (["SYNTH-PT-001"], [])


# --- Ordering for evaluation ----------------------------------------------------------------------


def test_without_ranking_candidates_are_taken_in_patient_id_order() -> None:
    assert order_for_evaluation(["SYNTH-PT-3", "SYNTH-PT-1", "SYNTH-PT-2"], None) == [
        "SYNTH-PT-1",
        "SYNTH-PT-2",
        "SYNTH-PT-3",
    ]


def test_ranking_takes_the_most_similar_first_and_never_drops_an_unranked_candidate() -> None:
    distances = {"SYNTH-PT-1": 0.4, "SYNTH-PT-2": 0.1, "SYNTH-PT-4": 0.1}

    ordered = order_for_evaluation(
        ["SYNTH-PT-1", "SYNTH-PT-2", "SYNTH-PT-3", "SYNTH-PT-4"], distances
    )

    assert ordered == ["SYNTH-PT-2", "SYNTH-PT-4", "SYNTH-PT-1", "SYNTH-PT-3"]


def test_cosine_distance_orders_by_angle_and_treats_a_zero_vector_as_farthest() -> None:
    assert math.isclose(cosine_distance([1.0, 0.0], [2.0, 0.0]), 0.0, abs_tol=1e-12)
    assert math.isclose(cosine_distance([1.0, 0.0], [0.0, 1.0]), 1.0)
    assert cosine_distance([0.0, 0.0], [1.0, 0.0]) == 2.0


# --- Nearest site and shortlist order -------------------------------------------------------------


def _site(name: str, distance: float | None, status: DistanceStatus) -> StudySiteRead:
    return StudySiteRead(
        facility_id=uuid.uuid4(),
        facility_name=name,
        city=None,
        state=None,
        zip_code=None,
        country=None,
        recruitment_status="RECRUITING",
        recruitment_status_known=True,
        local_contact_name=None,
        local_contact_email=None,
        distance_miles=distance,
        distance_status=status,
        location_precision=None,
    )


def _nearby(*sites: StudySiteRead, known: bool = True) -> NearbySites:
    return NearbySites(
        sites=list(sites),
        patient_location_known=known,
        beyond_radius_count=0,
        not_recruiting_count=0,
    )


def test_nearest_site_is_the_first_measured_site_within_the_radius() -> None:
    near = _site("Near", 3.2, DistanceStatus.MEASURED)

    assert nearest_site(_nearby(near, _site("Far", 40.0, DistanceStatus.MEASURED))) == (
        near,
        NearestSiteStatus.WITHIN_RADIUS,
    )


def test_no_measured_site_or_no_patient_location_is_reported_never_dropped() -> None:
    unknown = _site("Unmapped", None, DistanceStatus.SITE_LOCATION_UNKNOWN)
    unlocated = _site("Any", None, DistanceStatus.PATIENT_LOCATION_UNKNOWN)

    assert nearest_site(_nearby(unknown)) == (None, NearestSiteStatus.NONE_WITHIN_RADIUS)
    assert nearest_site(_nearby()) == (None, NearestSiteStatus.NONE_WITHIN_RADIUS)
    assert nearest_site(_nearby(unlocated, known=False)) == (
        None,
        NearestSiteStatus.PATIENT_LOCATION_UNKNOWN,
    )


def _entry(
    patient_id: str,
    status: EligibilityStatus,
    flags: int = 0,
    distance: float | None = None,
) -> ShortlistEntry:
    site = _site("Site", distance, DistanceStatus.MEASURED) if distance is not None else None
    return ShortlistEntry(
        match_id=uuid.uuid4(),
        patient_id=patient_id,
        overall_status=status,
        missing_information_flags=[f"flag {n}" for n in range(flags)],
        evaluated_at=EVALUATED_AT,
        is_stale=False,
        review_status=ReviewStatus.PENDING_REVIEW,
        source=CandidateSource.EVALUATED,
        nearest_site=site,
        nearest_site_status=(
            NearestSiteStatus.WITHIN_RADIUS if site else NearestSiteStatus.NONE_WITHIN_RADIUS
        ),
    )


def test_shortlist_orders_by_verdict_then_missing_workup_then_distance_then_id() -> None:
    eligible, potential = EligibilityStatus.ELIGIBLE, EligibilityStatus.POTENTIALLY_ELIGIBLE
    entries = [
        _entry("SYNTH-PT-1", potential, flags=0, distance=1.0),
        _entry("SYNTH-PT-2", eligible, flags=1, distance=1.0),
        _entry("SYNTH-PT-3", eligible, flags=0, distance=None),
        _entry("SYNTH-PT-4", eligible, flags=0, distance=50.0),
        _entry("SYNTH-PT-5", eligible, flags=0, distance=5.0),
        _entry("SYNTH-PT-6", eligible, flags=0, distance=5.0),
    ]

    ordered = [entry.patient_id for entry in shortlist_order(entries)]

    assert ordered == [
        "SYNTH-PT-5",
        "SYNTH-PT-6",
        "SYNTH-PT-4",
        "SYNTH-PT-3",  # no site in the radius: after every measured one, never dropped
        "SYNTH-PT-2",
        "SYNTH-PT-1",
    ]
