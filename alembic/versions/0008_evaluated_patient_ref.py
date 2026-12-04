"""Reference the patient chart each evaluation judged, instead of copying it.

- `evaluated_patient_audit_entry_id`: FK to the PATIENT_SEEDED audit entry holding that chart
  version. audit_logs is append-only (migration 0006), so the referenced chart cannot vanish.
- `evaluated_patient_sha256`: digest of the exact patient data sent to the model, so the chart
  rebuilt from that entry can be verified.

Both are NULL for existing matches: which chart version they judged was not recorded, and
guessing from the current ledger could point at the wrong one.

Revision ID: 0008_evaluated_patient_ref
Revises: 0007_evaluated_criteria
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_evaluated_patient_ref"
down_revision: str | Sequence[str] | None = "0007_evaluated_criteria"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "trial_matches", sa.Column("evaluated_patient_audit_entry_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "trial_matches", sa.Column("evaluated_patient_sha256", sa.String(length=64), nullable=True)
    )
    op.create_foreign_key(
        op.f("fk_trial_matches_evaluated_patient_audit_entry_id_audit_logs"),
        "trial_matches",
        "audit_logs",
        ["evaluated_patient_audit_entry_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_trial_matches_evaluated_patient_audit_entry_id_audit_logs"),
        "trial_matches",
        type_="foreignkey",
    )
    op.drop_column("trial_matches", "evaluated_patient_sha256")
    op.drop_column("trial_matches", "evaluated_patient_audit_entry_id")
