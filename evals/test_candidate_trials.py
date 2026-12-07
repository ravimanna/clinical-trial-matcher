"""Candidate-trial selection and representation rules (US-3.1): pure, no database."""

import uuid
from datetime import UTC, datetime, timedelta

from app.domain.candidate_trials import (
    MAX_EMBEDDING_TEXT_CHARS,
    embedding_source_sha256,
    needs_embedding,
    patient_query_text,
    select_candidate_trials,
    trial_embedding_text,
)
from app.schemas import (
    MissingDemographic,
    PatientClinicalContext,
    StoredEmbedding,
    StudyEmbeddingSource,
    TrialCandidateRecord,
)
from evals.helpers import core_patient

SYNCED = datetime(2026, 12, 1, tzinfo=UTC)


def _context(patient_id: str = "SYNTH-PT-001", **changes: object) -> PatientClinicalContext:
    item = core_patient(patient_id)
    return PatientClinicalContext.model_validate(item.model_dump() | changes)


def _record(
    nct_id: str, *, distance: float | None = None, **fields: object
) -> TrialCandidateRecord:
    values: dict[str, object] = {
        "nct_id": nct_id,
        "brief_title": f"Synthetic Study {nct_id}",
        "overall_status": "RECRUITING",
        "conditions": ["Breast Cancer"],
        "sex": "ALL",
        "min_age_years": 18,
        "max_age_years": 75,
        "last_synced_at": SYNCED,
        "cosine_distance": distance,
    }
    return TrialCandidateRecord.model_validate(values | fields)


def _source(**fields: object) -> StudyEmbeddingSource:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "nct_id": "NCT09990001",
        "brief_title": "HER2 Breast Study",
        "conditions": ["Breast Cancer", "HER2-positive"],
        "eligibility_criteria_raw": "Inclusion Criteria:\n* ECOG 0-1",
    }
    return StudyEmbeddingSource.model_validate(values | fields)


# --- Representation ---------------------------------------------------------------------------


def test_trial_text_is_deterministic_and_carries_title_conditions_and_criteria() -> None:
    text = trial_embedding_text(_source())

    assert text == trial_embedding_text(_source())
    assert text == (
        "Trial: HER2 Breast Study\n"
        "Conditions: Breast Cancer; HER2-positive\n"
        "Eligibility criteria:\nInclusion Criteria:\n* ECOG 0-1"
    )


def test_trial_without_criteria_text_is_still_represented_by_title_and_conditions() -> None:
    assert trial_embedding_text(_source(eligibility_criteria_raw=None)) == (
        "Trial: HER2 Breast Study\nConditions: Breast Cancer; HER2-positive"
    )


def test_very_long_criteria_are_truncated_to_the_model_limit() -> None:
    text = trial_embedding_text(
        _source(eligibility_criteria_raw="x" * (MAX_EMBEDDING_TEXT_CHARS * 2))
    )

    assert len(text) == MAX_EMBEDDING_TEXT_CHARS
    assert text.startswith("Trial: HER2 Breast Study")


def test_vector_is_refreshed_only_when_text_or_model_changed() -> None:
    sha = embedding_source_sha256("text")
    stored = StoredEmbedding(source_sha256=sha, embedding_model="model-a")

    assert not needs_embedding(sha, "model-a", stored)
    assert needs_embedding(embedding_source_sha256("changed"), "model-a", stored)
    assert needs_embedding(sha, "model-b", stored)
    assert needs_embedding(sha, "model-a", None)
    # No provider configured: an unchanged text keeps the vector it has.
    assert not needs_embedding(sha, None, stored)


def test_patient_query_text_carries_no_location_or_identifier() -> None:
    item = core_patient("SYNTH-PT-001")

    text = patient_query_text(_context())

    assert "HER2-positive" in text
    assert "Age: 54 years" in text
    for withheld in (item.patient_id, item.city, item.zip_code, str(item.latitude)):
        assert withheld is not None
        assert withheld not in text


# --- Selection and ordering -------------------------------------------------------------------


def test_only_recorded_hard_rule_exclusions_remove_a_trial() -> None:
    records = [
        _record("NCT00000001"),
        _record("NCT00000002", overall_status="COMPLETED"),
        _record("NCT00000003", max_age_years=50),  # patient is 54
        _record("NCT00000004", sex="MALE"),  # patient is female
        _record("NCT00000005", min_age_years=54, max_age_years=54),  # inclusive bounds
    ]

    selected = select_candidate_trials(records, _context())

    assert [c.nct_id for c in selected] == ["NCT00000001", "NCT00000005"]


def test_missing_demographics_keep_the_trial_and_are_reported() -> None:
    records = [_record("NCT00000001", sex="FEMALE", max_age_years=40)]

    [candidate] = select_candidate_trials(records, _context(age_years=None, sex=None))

    assert candidate.missing_demographics == [MissingDemographic.AGE, MissingDemographic.SEX]


def test_ranked_trials_come_first_nearest_first_then_unranked_newest_first() -> None:
    records = [
        _record("NCT00000001"),
        _record("NCT00000002", distance=0.4),
        _record("NCT00000003", last_synced_at=SYNCED + timedelta(days=1)),
        _record("NCT00000004", distance=0.1),
        _record("NCT00000005", distance=0.4),
    ]

    selected = select_candidate_trials(records, _context())

    assert [(c.nct_id, c.is_ranked) for c in selected] == [
        ("NCT00000004", True),
        ("NCT00000002", True),
        ("NCT00000005", True),
        ("NCT00000003", False),
        ("NCT00000001", False),
    ]
    assert selected[0].similarity == 0.9
    assert selected[-1].similarity is None
