"""Latest eligibility evaluation per (patient, study) pair (US-2.4), upserted on re-evaluation.

Revision ID: 0004_trial_matches
Revises: 0003_synthetic_patients
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_trial_matches"
down_revision: str | Sequence[str] | None = "0003_synthetic_patients"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trial_matches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("synthetic_patient_id", sa.Uuid(), nullable=False),
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("prefilter_passed", sa.Boolean(), nullable=False),
        sa.Column(
            "prefilter_exclusion_reasons", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("overall_status", sa.String(length=32), nullable=False),
        sa.Column("confidence_score", sa.Double(), nullable=False),
        sa.Column("summary_rationale", sa.Text(), nullable=False),
        sa.Column("clause_evaluations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "missing_information_flags", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("llm_model", sa.String(length=100), nullable=True),
        sa.Column("force_llm", sa.Boolean(), nullable=False),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["studies.id"],
            name=op.f("fk_trial_matches_study_id_studies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["synthetic_patient_id"],
            ["synthetic_patients.id"],
            name=op.f("fk_trial_matches_synthetic_patient_id_synthetic_patients"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trial_matches")),
        sa.UniqueConstraint(
            "synthetic_patient_id",
            "study_id",
            name=op.f("uq_trial_matches_synthetic_patient_id_study_id"),
        ),
    )
    op.create_index(
        op.f("ix_trial_matches_overall_status"), "trial_matches", ["overall_status"], unique=False
    )
    op.create_index(op.f("ix_trial_matches_study_id"), "trial_matches", ["study_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_trial_matches_study_id"), table_name="trial_matches")
    op.drop_index(op.f("ix_trial_matches_overall_status"), table_name="trial_matches")
    op.drop_table("trial_matches")
