"""Which plans let their owner add another business

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "plans",
        sa.Column("more_businesses", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute("UPDATE plans SET more_businesses = true WHERE key IN ('executive', 'premier')")


def downgrade() -> None:
    op.drop_column("plans", "more_businesses")
