"""Candidate-trial selection and ranking rules (US-3.1). Pure: no I/O, no ORM, no LLM SDK.

Two steps, and only the first may remove anything:

1. Hard rules. `evaluate_prefilter()` stays the single authority; a trial is a candidate unless
   it records an exclusion. A demographic the chart lacks keeps the trial in (US-2.2), flagged.
   The SQL query in front of this is only a speed-up that must return a superset.
2. Ranking. Candidates with a searchable representation are ordered by cosine distance to the
   patient query; the rest follow, unranked, so a missing vector can never hide a trial.

Also here: the exact text each side is represented by, and whether a stored vector is current.
"""

from collections.abc import Sequence

from app.core.hashing import sha256_hex
from app.domain.eligibility_prefilter import evaluate_prefilter
from app.schemas.candidate_trial import CandidateTrialRead, TrialCandidateRecord
from app.schemas.eligibility import PatientClinicalContext, StudyEvaluationRecord
from app.schemas.study import StoredEmbedding, StudyEmbeddingSource

# text-embedding-3-small accepts 8,191 tokens; ~3 characters per token for dense clinical text
# keeps a document under it. Only the tail of very long criteria is cut, which can lower a
# trial's rank but never removes it.
MAX_EMBEDDING_TEXT_CHARS = 24_000


def trial_embedding_text(source: StudyEmbeddingSource) -> str:
    """The document a trial is represented by: title, conditions, then the criteria text."""
    parts = [f"Trial: {source.brief_title.strip()}"]
    if source.conditions:
        parts.append(f"Conditions: {'; '.join(source.conditions)}")
    criteria = (source.eligibility_criteria_raw or "").strip()
    if criteria:
        parts.append(f"Eligibility criteria:\n{criteria}")
    return "\n".join(parts)[:MAX_EMBEDDING_TEXT_CHARS]


def embedding_source_sha256(text: str) -> str:
    """Digest of exactly the text that was embedded."""
    return sha256_hex(text)


def needs_embedding(source_sha256: str, model: str | None, stored: StoredEmbedding | None) -> bool:
    """True when there is no vector, the text changed, or a different model is configured.

    `model` is None when no provider is configured; the stored model is then left unjudged.
    """
    if stored is None or stored.source_sha256 != source_sha256:
        return True
    return model is not None and stored.embedding_model != model


def patient_query_text(patient: PatientClinicalContext) -> str:
    """The patient side of the search, built from the chart's clinical facts only.

    `PatientClinicalContext` has no location fields, and the synthetic patient ID is left out:
    nothing identifying is needed to find similar trials.
    """
    lines: list[str] = []
    if patient.age_years is not None:
        lines.append(f"Age: {patient.age_years} years")
    if patient.sex:
        lines.append(f"Sex: {patient.sex}")
    if patient.conditions:
        lines.append(
            "Conditions: "
            + "; ".join(f"{c.display} ({c.clinical_status})" for c in patient.conditions)
        )
    if patient.biomarkers:
        lines.append(
            "Biomarkers: "
            + "; ".join(
                " ".join(part for part in (b.name, b.result, _measurement(b.value, b.unit)) if part)
                for b in patient.biomarkers
            )
        )
    if patient.lab_results:
        lines.append(
            "Lab results: "
            + "; ".join(
                f"{lab.name} {_measurement(lab.value, lab.unit)}" for lab in patient.lab_results
            )
        )
    if patient.medications:
        lines.append(f"Medications: {'; '.join(patient.medications)}")
    if patient.ecog_performance_status is not None:
        lines.append(f"ECOG performance status: {patient.ecog_performance_status}")
    return "\n".join(lines)


def _measurement(value: float | None, unit: str | None) -> str:
    if value is None:
        return ""
    return f"{value:g} {unit}".strip() if unit else f"{value:g}"


def select_candidate_trials(
    records: Sequence[TrialCandidateRecord], patient: PatientClinicalContext
) -> list[CandidateTrialRead]:
    """Every trial the hard rules do not exclude, ranked ones first.

    Ranked: nearest first, then NCT ID. Unranked: most recently synced first, then NCT ID.
    """
    ranked: list[tuple[TrialCandidateRecord, CandidateTrialRead]] = []
    unranked: list[tuple[TrialCandidateRecord, CandidateTrialRead]] = []
    for record in records:
        prefilter = evaluate_prefilter(_hard_rule_facts(record), patient)
        if prefilter.exclusion_reasons:
            continue
        distance = record.cosine_distance
        candidate = CandidateTrialRead(
            nct_id=record.nct_id,
            brief_title=record.brief_title,
            conditions=list(record.conditions),
            is_ranked=distance is not None,
            similarity=None if distance is None else round(1.0 - distance, 6),
            missing_demographics=list(prefilter.missing_demographics),
        )
        (ranked if distance is not None else unranked).append((record, candidate))

    ranked.sort(key=lambda pair: (pair[0].cosine_distance, pair[0].nct_id))
    unranked.sort(key=lambda pair: pair[0].nct_id)
    # Stable: equal sync times keep NCT ID order.
    unranked.sort(key=lambda pair: pair[0].last_synced_at, reverse=True)
    return [candidate for _, candidate in (*ranked, *unranked)]


def _hard_rule_facts(record: TrialCandidateRecord) -> StudyEvaluationRecord:
    # The pre-filter reads only status, age limits and sex; criteria text is not needed here.
    return StudyEvaluationRecord(
        nct_id=record.nct_id,
        brief_title=record.brief_title,
        overall_status=record.overall_status,
        conditions=list(record.conditions),
        sex=record.sex,
        min_age_years=record.min_age_years,
        max_age_years=record.max_age_years,
    )
