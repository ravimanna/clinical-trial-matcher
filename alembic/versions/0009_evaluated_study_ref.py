"""Reference the trial version each evaluation used, as 0008 does for the patient chart.

- `evaluated_study_audit_entry_id`: FK to the STUDY_INGESTED audit entry holding the trial
  facts used (status, age limits, sex, title, conditions, criteria text).
- `evaluated_study_sha256`: digest of those facts, so the record rebuilt from that entry can be
  verified.

Both are NULL for existing matches (not recorded at the time; not backfilled). From this
revision on, the patient and trial references are recorded for every evaluation, including
hard-rule-only verdicts, which depend on age, sex and trial status just as much.

Revision ID: 0009_evaluated_study_ref
Revises: 0008_evaluated_patient_ref
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_evaluated_study_ref"
down_revision: str | Sequence[str] | None = "0008_evaluated_patient_ref"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "trial_matches", sa.Column("evaluated_study_audit_entry_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "trial_matches", sa.Column("evaluated_study_sha256", sa.String(length=64), nullable=True)
    )
    op.create_foreign_key(
        op.f("fk_trial_matches_evaluated_study_audit_entry_id_audit_logs"),
        "trial_matches",
        "audit_logs",
        ["evaluated_study_audit_entry_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_trial_matches_evaluated_study_audit_entry_id_audit_logs"),
        "trial_matches",
        type_="foreignkey",
    )
    op.drop_column("trial_matches", "evaluated_study_sha256")
    op.drop_column("trial_matches", "evaluated_study_audit_entry_id")
