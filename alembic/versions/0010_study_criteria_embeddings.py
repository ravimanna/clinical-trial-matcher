"""Move trial embeddings into their own table (US-3.1).

- `study_criteria_embeddings`: one vector per study, with the SHA-256 of the exact text embedded
  and the model, so only changed trials are re-embedded. Derived retrieval state, kept off the
  audited `studies` row so writing it never changes `last_synced_at` (which drives staleness).
- `studies.criteria_embedding` is dropped. It was never populated; the upgrade refuses to run if
  any row holds a vector, rather than discard data silently.

Revision ID: 0010_study_criteria_embeddings
Revises: 0009_evaluated_study_ref
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op

revision: str = "0010_study_criteria_embeddings"
down_revision: str | Sequence[str] | None = "0009_evaluated_study_ref"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    populated = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM studies WHERE criteria_embedding IS NOT NULL")
    )
    if populated:
        raise RuntimeError(
            f"{populated} studies hold a criteria_embedding; move them before dropping the column."
        )
    op.create_table(
        "study_criteria_embeddings",
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("embedding", pgvector.sqlalchemy.Vector(1536), nullable=False),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("embedding_model", sa.String(length=100), nullable=False),
        sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["studies.id"],
            name=op.f("fk_study_criteria_embeddings_study_id_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("study_id", name=op.f("pk_study_criteria_embeddings")),
    )
    op.drop_column("studies", "criteria_embedding")


def downgrade() -> None:
    # The vectors are rebuildable (POST /studies/embeddings/refresh), so none are carried back.
    op.add_column(
        "studies",
        sa.Column(
            "criteria_embedding",
            pgvector.sqlalchemy.Vector(1536),
            autoincrement=False,
            nullable=True,
        ),
    )
    op.drop_table("study_criteria_embeddings")
