"""The business's existing number, forwarded to the assistant's

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("answering_rules", sa.Column("own_number", sa.Text(), nullable=True))
    op.add_column(
        "answering_rules",
        sa.Column("forwarding", sa.Text(), server_default="none", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_answering_rules_own_number"),
        "answering_rules",
        "own_number IS NULL OR own_number ~ '^\\+[1-9][0-9]{6,14}$'",
    )
    op.create_check_constraint(
        op.f("ck_answering_rules_forwarding_needs_number"),
        "answering_rules",
        "forwarding = 'none' OR own_number IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_answering_rules_forwarding"),
        "answering_rules",
        "forwarding IN ('none', 'all', 'unanswered')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_answering_rules_forwarding"), "answering_rules", type_="check")
    op.drop_constraint(
        op.f("ck_answering_rules_forwarding_needs_number"), "answering_rules", type_="check"
    )
    op.drop_constraint(op.f("ck_answering_rules_own_number"), "answering_rules", type_="check")
    op.drop_column("answering_rules", "forwarding")
    op.drop_column("answering_rules", "own_number")
