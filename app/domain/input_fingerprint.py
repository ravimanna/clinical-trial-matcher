"""Fingerprints of the inputs an evaluation used, so a stored match can tell what changed since.

A match records the digest of the patient chart, the trial facts and the criteria text it was
judged on. Comparing those with digests of the current data answers "has this input changed
since evaluation?" without copying the inputs into every match.
"""

from typing import Any

from pydantic import BaseModel

from app.core.hashing import canonical_sha256, sha256_hex
from app.schemas.eligibility import TrialCriteriaContext


def record_sha256(record: BaseModel) -> str:
    """Digest of exactly the data an evaluation used (canonical JSON, as the ledger hashes)."""
    return canonical_sha256(record.model_dump(mode="json"))


def criteria_text_sha256(raw: str) -> str:
    """Digest of the criteria text exactly as stored, to detect later changes to it."""
    return sha256_hex(raw)


def changed_since_evaluation(evaluated_sha256: str | None, current_sha256: str) -> bool | None:
    """True/False when the evaluation recorded a digest; None when it predates fingerprinting."""
    return None if evaluated_sha256 is None else current_sha256 != evaluated_sha256


def evaluated_criteria_record(trial: TrialCriteriaContext) -> dict[str, Any]:
    """What the model was asked, frozen with the match: the numbered items it had to answer, or
    the raw text when the criteria could not be numbered, plus a digest of the source text.

    Called only when the model ran, so the trial always has criteria text here.
    """
    raw = trial.eligibility_criteria_raw or ""
    return {
        "evaluated_criteria": [item.model_dump(mode="json") for item in trial.criteria],
        "evaluated_criteria_raw": None if trial.criteria else raw,
        "evaluated_criteria_sha256": criteria_text_sha256(raw),
    }
