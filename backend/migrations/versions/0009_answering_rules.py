"""Answering rules

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from migrations.tenancy import protect_tenant_table

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "answering_rules",
        sa.Column("transfer_number", sa.Text(), nullable=True),
        sa.Column("transfer_when", sa.Text(), server_default="never", nullable=False),
        sa.Column("after_hours", sa.Text(), server_default="answer", nullable=False),
        sa.Column("screen_spam", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "blocked_numbers", postgresql.ARRAY(sa.Text()), server_default="{}", nullable=False
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "after_hours IN ('answer', 'message_only')", name=op.f("ck_answering_rules_after_hours")
        ),
        sa.CheckConstraint(
            "transfer_number IS NULL OR transfer_number ~ '^\\+[1-9][0-9]{6,14}$'",
            name=op.f("ck_answering_rules_transfer_number"),
        ),
        sa.CheckConstraint(
            "transfer_when = 'never' OR transfer_number IS NOT NULL",
            name=op.f("ck_answering_rules_transfer_needs_number"),
        ),
        sa.CheckConstraint(
            "transfer_when IN ('never', 'open_hours', 'always')",
            name=op.f("ck_answering_rules_transfer_when"),
        ),
        sa.CheckConstraint(
            "cardinality(blocked_numbers) <= 200", name=op.f("ck_answering_rules_blocked_numbers")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_answering_rules_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_answering_rules")),
        sa.UniqueConstraint("tenant_id", name=op.f("uq_answering_rules_tenant_id")),
    )
    op.add_column("calls", sa.Column("transfer_status", sa.Text(), nullable=True))
    op.add_column(
        "calls",
        sa.Column(
            "screened_as_spam", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )

    protect_tenant_table("answering_rules", grants="SELECT, INSERT, UPDATE")
    op.create_check_constraint(
        op.f("ck_calls_transfer_status"),
        "calls",
        "transfer_status IN ('requested', 'answered', 'unanswered')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_calls_transfer_status"), "calls")
    op.drop_column("calls", "screened_as_spam")
    op.drop_column("calls", "transfer_status")
    op.drop_table("answering_rules")
