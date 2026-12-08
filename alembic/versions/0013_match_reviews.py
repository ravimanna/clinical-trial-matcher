"""Clinician sign-off on AI recommendations (US-4.2): the append-only `match_reviews` table.

- One row per review: the decision (ACCEPTED or REJECTED), the reason, who reviewed in which
  role, when, and which evaluation they reviewed (its `evaluated_at` and MATCH_EVALUATED audit
  entry). The match itself is never edited; its review status is derived on read.
- `sequence`: a database-assigned identity ordering reviews, so "latest" never depends on clock
  ties.
- A trigger rejects UPDATE, DELETE and TRUNCATE: reviews are only ever added, a later review
  superseding an earlier one. As for the audit ledger (0006), a superuser or the table owner can
  still disable it; each review is also audited as MATCH_REVIEWED.

Revision ID: 0013_match_reviews
Revises: 0012_reasoning_version
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_match_reviews"
down_revision: str | Sequence[str] | None = "0012_reasoning_version"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APPEND_ONLY_FUNCTION = "match_reviews_reject_mutation"
ROW_TRIGGER = "trg_match_reviews_append_only"
TRUNCATE_TRIGGER = "trg_match_reviews_no_truncate"


def upgrade() -> None:
    op.create_table(
        "match_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("trial_match_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("reviewer_id", sa.String(length=100), nullable=False),
        sa.Column("reviewer_role", sa.String(length=50), nullable=False),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evaluated_audit_entry_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["evaluated_audit_entry_id"],
            ["audit_logs.id"],
            name=op.f("fk_match_reviews_evaluated_audit_entry_id_audit_logs"),
        ),
        sa.ForeignKeyConstraint(
            ["trial_match_id"],
            ["trial_matches.id"],
            name=op.f("fk_match_reviews_trial_match_id_trial_matches"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_match_reviews")),
        sa.UniqueConstraint("sequence", name=op.f("uq_match_reviews_sequence")),
    )
    op.create_index(
        op.f("ix_match_reviews_trial_match_id"), "match_reviews", ["trial_match_id"], unique=False
    )

    op.execute(
        f"""
        CREATE FUNCTION {APPEND_ONLY_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'match_reviews is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON match_reviews "
        f"FOR EACH ROW EXECUTE FUNCTION {APPEND_ONLY_FUNCTION}()"
    )
    op.execute(
        f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON match_reviews "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {APPEND_ONLY_FUNCTION}()"
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER {TRUNCATE_TRIGGER} ON match_reviews")
    op.execute(f"DROP TRIGGER {ROW_TRIGGER} ON match_reviews")
    op.execute(f"DROP FUNCTION {APPEND_ONLY_FUNCTION}()")
    op.drop_index(op.f("ix_match_reviews_trial_match_id"), table_name="match_reviews")
    op.drop_table("match_reviews")
