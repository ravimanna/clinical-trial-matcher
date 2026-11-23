"""Synthetic FHIR-aligned patient registry (US-2.1), upserted by natural key patient_id.

Revision ID: 0003_synthetic_patients
Revises: 0002_studies_mdm_and_audit
Create Date: 2026-11-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_synthetic_patients"
down_revision: str | Sequence[str] | None = "0002_studies_mdm_and_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "synthetic_patients",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.String(length=64), nullable=False),
        sa.Column("age_years", sa.Integer(), nullable=True),
        sa.Column("sex", sa.String(length=16), nullable=True),
        sa.Column("conditions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("biomarkers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("lab_results", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("medications", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("ecog_performance_status", sa.Integer(), nullable=True),
        sa.Column("city", sa.String(length=100), nullable=True),
        sa.Column("state", sa.String(length=50), nullable=True),
        sa.Column("zip_code", sa.String(length=20), nullable=True),
        sa.Column("latitude", sa.Double(), nullable=True),
        sa.Column("longitude", sa.Double(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_synthetic_patients")),
    )
    op.create_index(
        op.f("ix_synthetic_patients_patient_id"), "synthetic_patients", ["patient_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_synthetic_patients_patient_id"), table_name="synthetic_patients")
    op.drop_table("synthetic_patients")
