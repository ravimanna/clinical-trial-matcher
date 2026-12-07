"""US zip-code centre points for site distance (US-3.2).

- `zip_centroids`: one row per Census ZCTA with its internal point. Reference data only: the
  table is filled by `POST /api/v1/reference-data/zip-centroids/refresh`, never by a migration,
  so first setup and every later refresh go through one loader.

Revision ID: 0011_zip_centroids
Revises: 0010_study_criteria_embeddings
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_zip_centroids"
down_revision: str | Sequence[str] | None = "0010_study_criteria_embeddings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "zip_centroids",
        sa.Column("zip_code", sa.String(length=5), nullable=False),
        sa.Column("latitude", sa.Double(), nullable=False),
        sa.Column("longitude", sa.Double(), nullable=False),
        sa.Column("source_vintage", sa.String(length=50), nullable=False),
        sa.PrimaryKeyConstraint("zip_code", name=op.f("pk_zip_centroids")),
    )


def downgrade() -> None:
    op.drop_table("zip_centroids")
