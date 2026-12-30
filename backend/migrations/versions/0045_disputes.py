"""How far a disputed payment has got, and when the bank wants an answer

Revision ID: 0045
Revises: 0044
"""

import sqlalchemy as sa
from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("invoice_payments", sa.Column("dispute", sa.Text()))
    op.add_column("invoice_payments", sa.Column("answer_by", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        op.f("ck_invoice_payments_dispute"),
        "invoice_payments",
        "dispute IN ('asked', 'open', 'waiting', 'lost', 'won')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_invoice_payments_dispute"), "invoice_payments")
    op.drop_column("invoice_payments", "answer_by")
    op.drop_column("invoice_payments", "dispute")
