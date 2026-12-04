"""Rename trial_matches.confidence_score to model_reported_confidence, now nullable.

The value is the LLM's self-reported, uncalibrated confidence. Pre-filter-only verdicts used to
store a synthetic 1.0; no model produced those, so they become NULL (identified by
`llm_model IS NULL`). The audit ledger keeps the original snapshots unchanged.

`MISSING_DEMOGRAPHICS` is no longer an exclusion reason: missing demographics now yield a
POTENTIALLY_ELIGIBLE verdict with a "not recorded" flag. A stored match carrying the old code
holds a verdict the current rules would not produce, and rewriting a clinical verdict in a
migration would bypass the audit trail, so the upgrade refuses until an operator deletes those
rows (their full history stays in `audit_logs`); re-evaluate the pairs after upgrading.

Revision ID: 0005_model_reported_confidence
Revises: 0004_trial_matches
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_model_reported_confidence"
down_revision: str | Sequence[str] | None = "0004_trial_matches"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _refuse_legacy_missing_demographics() -> None:
    legacy = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM trial_matches "
            "WHERE prefilter_exclusion_reasons ? 'MISSING_DEMOGRAPHICS'"
        )
    )
    if legacy:
        raise RuntimeError(
            f"{legacy} trial_matches row(s) carry the retired MISSING_DEMOGRAPHICS exclusion. "
            "Delete them (their history stays in audit_logs), upgrade, then re-evaluate the pairs."
        )


def upgrade() -> None:
    _refuse_legacy_missing_demographics()
    op.alter_column(
        "trial_matches",
        "confidence_score",
        new_column_name="model_reported_confidence",
        existing_type=sa.Double(),
        nullable=True,
    )
    op.execute("UPDATE trial_matches SET model_reported_confidence = NULL WHERE llm_model IS NULL")


def downgrade() -> None:
    op.execute(
        "UPDATE trial_matches SET model_reported_confidence = 1.0 "
        "WHERE model_reported_confidence IS NULL"
    )
    op.alter_column(
        "trial_matches",
        "model_reported_confidence",
        new_column_name="confidence_score",
        existing_type=sa.Double(),
        nullable=False,
    )
