"""Evaluated-input fingerprints (app/domain/input_fingerprint.py)."""

from app.core.hashing import canonical_sha256
from app.domain.input_fingerprint import (
    changed_since_evaluation,
    criteria_text_sha256,
    evaluated_criteria_record,
    record_sha256,
)
from app.schemas.eligibility import ClauseType, CriterionItem, TrialCriteriaContext

_TRIAL = TrialCriteriaContext(
    nct_id="NCT09990001",
    brief_title="Synthetic trial",
    eligibility_criteria_raw="Inclusion Criteria:\n* Adult",
    sex="ALL",
)


def test_record_digest_is_the_ledger_digest_of_its_json_form() -> None:
    assert record_sha256(_TRIAL) == canonical_sha256(_TRIAL.model_dump(mode="json"))


def test_changed_since_evaluation_is_unknown_without_a_recorded_digest() -> None:
    assert changed_since_evaluation(None, "abc") is None
    assert changed_since_evaluation("abc", "abc") is False
    assert changed_since_evaluation("abc", "def") is True


def test_criteria_record_keeps_raw_text_only_when_criteria_were_not_numbered() -> None:
    numbered = _TRIAL.model_copy(
        update={
            "criteria": [
                CriterionItem(criterion_id="I1", clause_type=ClauseType.INCLUSION, text="Adult")
            ]
        }
    )

    assert (
        evaluated_criteria_record(_TRIAL)["evaluated_criteria_raw"]
        == _TRIAL.eligibility_criteria_raw
    )
    assert evaluated_criteria_record(numbered)["evaluated_criteria_raw"] is None
    assert evaluated_criteria_record(numbered)["evaluated_criteria"] == [
        {"criterion_id": "I1", "clause_type": "INCLUSION", "text": "Adult"}
    ]
    assert evaluated_criteria_record(numbered)["evaluated_criteria_sha256"] == criteria_text_sha256(
        "Inclusion Criteria:\n* Adult"
    )
