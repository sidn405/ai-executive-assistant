"""Call fallbacks

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("fallback", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_calls_fallback"), "calls", "fallback IN ('message_mode', 'speech')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_calls_fallback"), "calls")
    op.drop_column("calls", "fallback")
