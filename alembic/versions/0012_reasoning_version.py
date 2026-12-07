"""Record the reasoning contract each AI verdict was produced under (US-2.3).

- `reasoning_version`: "2" from this revision on, when the model answers whether the chart shows
  each criterion's condition and code derives satisfied / violated from the criterion's
  direction. NULL when no model ran.

Existing matches stay NULL: their model chose each clause's status itself, which reversed
exclusion criteria in live screening. They are not rewritten (a clinical verdict is never
changed by a migration); cohort screening re-evaluates them instead of reusing them.

Revision ID: 0012_reasoning_version
Revises: 0011_zip_centroids
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_reasoning_version"
down_revision: str | Sequence[str] | None = "0011_zip_centroids"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "trial_matches", sa.Column("reasoning_version", sa.String(length=16), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("trial_matches", "reasoning_version")
