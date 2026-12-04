"""Freeze what each evaluation asked the model: criteria list, raw-text fallback, text digest.

- `evaluated_criteria`: the numbered items sent to the model. Existing rows get `[]` (the
  temporary server default fills them, then is dropped so the application stays the only
  writer). They are deliberately not backfilled from the study's current text, which may
  differ from the text those matches were evaluated against.
- `evaluated_criteria_raw`: the free text sent when the criteria could not be numbered.
- `evaluated_criteria_sha256`: digest of the study's criteria text at evaluation time.

Revision ID: 0007_evaluated_criteria
Revises: 0006_audit_ledger_hardening
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_evaluated_criteria"
down_revision: str | Sequence[str] | None = "0006_audit_ledger_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "trial_matches",
        sa.Column(
            "evaluated_criteria",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.alter_column("trial_matches", "evaluated_criteria", server_default=None)
    op.add_column("trial_matches", sa.Column("evaluated_criteria_raw", sa.Text(), nullable=True))
    op.add_column(
        "trial_matches", sa.Column("evaluated_criteria_sha256", sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("trial_matches", "evaluated_criteria_sha256")
    op.drop_column("trial_matches", "evaluated_criteria_raw")
    op.drop_column("trial_matches", "evaluated_criteria")
