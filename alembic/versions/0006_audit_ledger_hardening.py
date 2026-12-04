"""Harden the audit ledger: insertion sequence, full-entry digests, append-only trigger.

- `sequence`: a database-assigned identity, used to order entries that share a timestamp.
  Existing rows are numbered when the column is added.
- `digest_version`: existing rows are version 1 (digest over the snapshot only) and keep
  verifying exactly as before. New rows are written as version 2 (digest over every attribution
  field plus the snapshot) by the application; the column has no default, so a writer that
  does not state its scheme is rejected.
- A trigger rejects UPDATE, DELETE and TRUNCATE on audit_logs. It stops the application and
  ordinary SQL; a superuser or the table owner can still disable it, which is why the digests
  remain the tamper-evidence mechanism.

Revision ID: 0006_audit_ledger_hardening
Revises: 0005_model_reported_confidence
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_audit_ledger_hardening"
down_revision: str | Sequence[str] | None = "0005_model_reported_confidence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APPEND_ONLY_FUNCTION = "audit_logs_reject_mutation"
ROW_TRIGGER = "trg_audit_logs_append_only"
TRUNCATE_TRIGGER = "trg_audit_logs_no_truncate"


def upgrade() -> None:
    op.add_column(
        "audit_logs",
        sa.Column("sequence", sa.BigInteger(), sa.Identity(always=True), nullable=False),
    )
    op.create_unique_constraint(op.f("uq_audit_logs_sequence"), "audit_logs", ["sequence"])

    op.add_column(
        "audit_logs",
        sa.Column("digest_version", sa.SmallInteger(), server_default="1", nullable=False),
    )
    # The default only labels pre-existing rows; new rows must state their digest scheme.
    op.alter_column("audit_logs", "digest_version", server_default=None)

    op.execute(
        f"""
        CREATE FUNCTION {APPEND_ONLY_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON audit_logs "
        f"FOR EACH ROW EXECUTE FUNCTION {APPEND_ONLY_FUNCTION}()"
    )
    op.execute(
        f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON audit_logs "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {APPEND_ONLY_FUNCTION}()"
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER {TRUNCATE_TRIGGER} ON audit_logs")
    op.execute(f"DROP TRIGGER {ROW_TRIGGER} ON audit_logs")
    op.execute(f"DROP FUNCTION {APPEND_ONLY_FUNCTION}()")
    # Version-2 digests cannot be re-expressed as version 1 without rewriting the ledger, so a
    # downgrade leaves them unverifiable under the old code rather than silently re-hashing.
    op.drop_column("audit_logs", "digest_version")
    op.drop_constraint(op.f("uq_audit_logs_sequence"), "audit_logs", type_="unique")
    op.drop_column("audit_logs", "sequence")
