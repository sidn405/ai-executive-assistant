"""Callers put through only in an emergency

Revision ID: 0032
Revises: 0031
"""

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

BEFORE = "'never', 'open_hours', 'always'"
NOW = "'never', 'emergency', 'open_hours', 'always'"


def allow(values: str) -> None:
    name = op.f("ck_answering_rules_transfer_when")
    op.drop_constraint(name, "answering_rules")
    op.create_check_constraint(name, "answering_rules", f"transfer_when IN ({values})")


def upgrade() -> None:
    allow(NOW)


def downgrade() -> None:
    # The nearest choice left that rings nobody who didn't agree to it.
    op.execute("ALTER TABLE answering_rules NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE answering_rules SET transfer_when = 'never' WHERE transfer_when = 'emergency'"
    )
    op.execute("ALTER TABLE answering_rules FORCE ROW LEVEL SECURITY")
    allow(BEFORE)
