"""Studies, canonical facility MDM (study_facilities), and the append-only audit ledger.

Revision ID: 0002_studies_mdm_and_audit
Revises: 0001_enable_pgvector
Create Date: 2026-11-20
"""

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_studies_mdm_and_audit"
down_revision: str | Sequence[str] | None = "0001_enable_pgvector"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("entity_type", sa.String(length=50), nullable=False),
        sa.Column("entity_id", sa.String(length=100), nullable=False),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("actor_id", sa.String(length=100), nullable=False),
        sa.Column("actor_role", sa.String(length=50), nullable=False),
        sa.Column("reason_for_change", sa.Text(), nullable=True),
        sa.Column("payload_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "recorded_at_utc",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
    )
    op.create_index(op.f("ix_audit_logs_action"), "audit_logs", ["action"], unique=False)
    op.create_index(op.f("ix_audit_logs_entity_id"), "audit_logs", ["entity_id"], unique=False)
    op.create_index(op.f("ix_audit_logs_entity_type"), "audit_logs", ["entity_type"], unique=False)
    op.create_index(
        op.f("ix_audit_logs_recorded_at_utc"), "audit_logs", ["recorded_at_utc"], unique=False
    )
    op.create_table(
        "facilities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("canonical_key", sa.String(length=64), nullable=False),
        sa.Column("facility_name", sa.Text(), nullable=False),
        sa.Column("city", sa.String(length=100), nullable=True),
        sa.Column("state", sa.String(length=100), nullable=True),
        sa.Column("zip_code", sa.String(length=20), nullable=True),
        sa.Column("country", sa.String(length=100), nullable=True),
        sa.Column("latitude", sa.Double(), nullable=True),
        sa.Column("longitude", sa.Double(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_facilities")),
    )
    op.create_index(
        op.f("ix_facilities_canonical_key"), "facilities", ["canonical_key"], unique=True
    )
    op.create_index(op.f("ix_facilities_city"), "facilities", ["city"], unique=False)
    op.create_index(op.f("ix_facilities_country"), "facilities", ["country"], unique=False)
    op.create_index(op.f("ix_facilities_state"), "facilities", ["state"], unique=False)
    op.create_table(
        "studies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("nct_id", sa.String(length=20), nullable=False),
        sa.Column("brief_title", sa.Text(), nullable=False),
        sa.Column("official_title", sa.Text(), nullable=True),
        sa.Column("overall_status", sa.String(length=50), nullable=False),
        sa.Column("phase", sa.String(length=50), nullable=True),
        sa.Column("conditions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("interventions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("eligibility_criteria_raw", sa.Text(), nullable=True),
        sa.Column("criteria_embedding", pgvector.sqlalchemy.Vector(1536), nullable=True),
        sa.Column("sex", sa.String(length=20), nullable=False),
        sa.Column("min_age_years", sa.Integer(), nullable=True),
        sa.Column("max_age_years", sa.Integer(), nullable=True),
        sa.Column("healthy_volunteers", sa.Boolean(), nullable=False),
        sa.Column(
            "last_synced_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studies")),
    )
    op.create_index(op.f("ix_studies_nct_id"), "studies", ["nct_id"], unique=True)
    op.create_index(op.f("ix_studies_overall_status"), "studies", ["overall_status"], unique=False)
    op.create_table(
        "study_facilities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("facility_id", sa.Uuid(), nullable=False),
        sa.Column("recruitment_status", sa.String(length=50), nullable=True),
        sa.Column("local_contact_name", sa.String(length=200), nullable=True),
        sa.Column("local_contact_email", sa.String(length=200), nullable=True),
        sa.ForeignKeyConstraint(
            ["facility_id"],
            ["facilities.id"],
            name=op.f("fk_study_facilities_facility_id_facilities"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["studies.id"],
            name=op.f("fk_study_facilities_study_id_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_study_facilities")),
        sa.UniqueConstraint(
            "study_id", "facility_id", name=op.f("uq_study_facilities_study_id_facility_id")
        ),
    )
    op.create_index(
        op.f("ix_study_facilities_facility_id"), "study_facilities", ["facility_id"], unique=False
    )
    op.create_index(
        op.f("ix_study_facilities_recruitment_status"),
        "study_facilities",
        ["recruitment_status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_study_facilities_study_id"), "study_facilities", ["study_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_study_facilities_study_id"), table_name="study_facilities")
    op.drop_index(op.f("ix_study_facilities_recruitment_status"), table_name="study_facilities")
    op.drop_index(op.f("ix_study_facilities_facility_id"), table_name="study_facilities")
    op.drop_table("study_facilities")
    op.drop_index(op.f("ix_studies_overall_status"), table_name="studies")
    op.drop_index(op.f("ix_studies_nct_id"), table_name="studies")
    op.drop_table("studies")
    op.drop_index(op.f("ix_facilities_state"), table_name="facilities")
    op.drop_index(op.f("ix_facilities_country"), table_name="facilities")
    op.drop_index(op.f("ix_facilities_city"), table_name="facilities")
    op.drop_index(op.f("ix_facilities_canonical_key"), table_name="facilities")
    op.drop_table("facilities")
    op.drop_index(op.f("ix_audit_logs_recorded_at_utc"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_entity_type"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_entity_id"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_action"), table_name="audit_logs")
    op.drop_table("audit_logs")
