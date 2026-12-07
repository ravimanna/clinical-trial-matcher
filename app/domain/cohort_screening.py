"""Cohort screening rules (US-3.3). Pure: no I/O, no ORM, no LLM SDK.

Three things may shape a screening, and only the first may remove a patient:

1. Hard rules. `evaluate_prefilter()` stays the single authority (decision D-1). A patient is a
   candidate unless the chart records a fact that excludes them; a missing age or sex keeps the
   patient in, as single-pair evaluation does.
2. Ranking. When there are more candidates than the run may evaluate, similarity of the chart to
   the trial chooses who goes first. Everyone else is counted as not yet evaluated (D-4).
3. Distance. The nearest recruiting site orders the shortlist. A candidate with no site in the
   radius, or no known location, is shortlisted last, never dropped (D-2).
"""

import math
from collections import Counter
from collections.abc import Mapping, Sequence

from app.domain.eligibility_prefilter import evaluate_prefilter
from app.domain.input_fingerprint import record_sha256
from app.schemas.cohort_screening import (
    ExistingMatchRecord,
    NearestSiteStatus,
    ScreeningPatientRecord,
    ScreeningPlan,
    ShortlistEntry,
)
from app.schemas.eligibility import (
    REASONING_CONTRACT_VERSION,
    EligibilityStatus,
    PreFilterExclusionReason,
    StudyEvaluationRecord,
)
from app.schemas.study_site import DistanceStatus, NearbySites, StudySiteRead

_VERDICT_RANK = {EligibilityStatus.ELIGIBLE: 0, EligibilityStatus.POTENTIALLY_ELIGIBLE: 1}


def is_reusable(
    match: ExistingMatchRecord,
    *,
    patient_sha256: str,
    study_sha256: str,
    current_model: str | None,
) -> bool:
    """A stored result decides this run only if it judged exactly today's chart and trial, under
    today's reasoning contract and model.

    `is_stale` alone compares timestamps; the fingerprints make "same chart and trial" a check of
    content. A match stored before fingerprints were recorded is never reused. An AI verdict from
    an earlier reasoning contract is never reused either: under the old one the model chose each
    clause's status itself and reversed exclusions. Nor is one from another model, so switching
    models re-judges every candidate instead of keeping the old model's verdicts. With no model
    configured (`current_model` None) a current AI verdict is still reused: re-evaluating it could
    only fail. Hard-rule-only verdicts have no model reasoning.
    """
    model = match.summary.llm_model
    reasoning_current = model is None or (
        match.reasoning_version == REASONING_CONTRACT_VERSION
        and (current_model is None or model == current_model)
    )
    return (
        reasoning_current
        and not match.summary.is_stale
        and match.evaluated_patient_sha256 == patient_sha256
        and match.evaluated_study_sha256 == study_sha256
    )


def plan_screening(
    study: StudyEvaluationRecord,
    patients: Sequence[ScreeningPatientRecord],
    existing: Mapping[str, ExistingMatchRecord],
    *,
    current_model: str | None,
) -> ScreeningPlan:
    """Sort every patient into excluded, reused or pending (in patient ID order)."""
    study_sha256 = record_sha256(study)
    excluded: list[str] = []
    reasons: Counter[PreFilterExclusionReason] = Counter()
    reused: list[ExistingMatchRecord] = []
    pending: list[str] = []
    for patient in sorted(patients, key=lambda p: p.chart.patient_id):
        patient_id = patient.chart.patient_id
        prefilter = evaluate_prefilter(study, patient.chart)
        if prefilter.excluded:
            excluded.append(patient_id)
            reasons.update(prefilter.exclusion_reasons)
            continue
        match = existing.get(patient_id)
        if match is not None and is_reusable(
            match,
            patient_sha256=record_sha256(patient.chart),
            study_sha256=study_sha256,
            current_model=current_model,
        ):
            reused.append(match)
        else:
            pending.append(patient_id)
    return ScreeningPlan(
        excluded_patient_ids=excluded,
        # Fixed order (the enum's), so the same screening always reports the same way.
        excluded_by_reason={
            reason: reasons[reason] for reason in PreFilterExclusionReason if reason in reasons
        },
        reused=reused,
        pending_patient_ids=pending,
    )


def cosine_distance(left: Sequence[float], right: Sequence[float]) -> float:
    """1 - cosine similarity; a zero vector is as far as possible (2.0), never nearest."""
    norm = math.sqrt(sum(x * x for x in left)) * math.sqrt(sum(y * y for y in right))
    if norm == 0:
        return 2.0
    return 1.0 - sum(x * y for x, y in zip(left, right, strict=True)) / norm


def order_for_evaluation(
    pending_patient_ids: Sequence[str], distances: Mapping[str, float] | None
) -> list[str]:
    """Most similar first when ranked, otherwise patient ID order; ties break on patient ID.

    The order only decides who is evaluated before the cap is reached. A candidate without a
    distance is placed after the ranked ones, never left out.
    """
    if distances is None:
        return sorted(pending_patient_ids)
    return sorted(
        pending_patient_ids,
        key=lambda patient_id: (
            patient_id not in distances,
            distances.get(patient_id, 0.0),
            patient_id,
        ),
    )


def nearest_site(nearby: NearbySites) -> tuple[StudySiteRead | None, NearestSiteStatus]:
    """The nearest measured site within the radius, and why there is none when there is none."""
    if not nearby.patient_location_known:
        return None, NearestSiteStatus.PATIENT_LOCATION_UNKNOWN
    for site in nearby.sites:
        if site.distance_status is DistanceStatus.MEASURED:
            return site, NearestSiteStatus.WITHIN_RADIUS
    return None, NearestSiteStatus.NONE_WITHIN_RADIUS


def shortlist_order(entries: Sequence[ShortlistEntry]) -> list[ShortlistEntry]:
    """Verdict, then fewest missing-workup flags, then nearest site, then patient ID.

    Never the model's self-reported confidence: it is uncalibrated (US-2.3). A candidate without
    a measured nearest site sorts after every candidate with one at the same verdict and flags.
    """
    return sorted(entries, key=_shortlist_key)


def _shortlist_key(entry: ShortlistEntry) -> tuple[int, int, float, str]:
    site = entry.nearest_site
    distance = site.distance_miles if site is not None else None
    return (
        _VERDICT_RANK[entry.overall_status],
        len(entry.missing_information_flags),
        distance if distance is not None else math.inf,
        entry.patient_id,
    )
