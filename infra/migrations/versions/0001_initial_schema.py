"""Initial production schema: bitemporal facts, double-entry triggers, audit immutability, HITL."""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "postgres" / "init.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_audit_immutable ON audit_events;
        DROP FUNCTION IF EXISTS forbid_audit_mutation();
        DROP TRIGGER IF EXISTS trg_ledger_conservation ON ledger_postings;
        DROP FUNCTION IF EXISTS enforce_double_entry_conservation();
        DROP TABLE IF EXISTS skill_versions;
        DROP TABLE IF EXISTS hitl_approvals;
        DROP TABLE IF EXISTS audit_events;
        DROP TABLE IF EXISTS durable_checkpoints;
        DROP TABLE IF EXISTS ledger_postings;
        DROP TABLE IF EXISTS ledger_journals;
        DROP TABLE IF EXISTS bitemporal_facts;
        """
    )
