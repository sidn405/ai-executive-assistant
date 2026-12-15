"""Leads

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "leads",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("call_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("stage", sa.Text(), server_default="new", nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("estimated_value_cents", sa.Integer(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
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
            "(stage IN ('won', 'lost')) = (closed_at IS NOT NULL)",
            name=op.f("ck_leads_closed_when_won_or_lost"),
        ),
        sa.CheckConstraint("source IN ('call', 'manual')", name=op.f("ck_leads_source")),
        sa.CheckConstraint(
            "stage IN ('new', 'contacted', 'quoted', 'won', 'lost')", name=op.f("ck_leads_stage")
        ),
        sa.CheckConstraint(
            "char_length(title) BETWEEN 1 AND 200", name=op.f("ck_leads_title_length")
        ),
        sa.CheckConstraint(
            "estimated_value_cents BETWEEN 0 AND 100000000",
            name=op.f("ck_leads_estimated_value_cents"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["calls.tenant_id", "calls.id"],
            name=op.f("fk_leads_tenant_id_call_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_leads_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f("fk_leads_tenant_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_leads")),
        sa.UniqueConstraint("tenant_id", "call_id", name=op.f("uq_leads_tenant_id_call_id")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_leads_tenant_id_id")),
    )
    op.create_index("ix_leads_tenant_id_stage", "leads", ["tenant_id", "stage"], unique=False)
    # Leads are closed as lost, not deleted.
    protect_tenant_table("leads", grants="SELECT, INSERT, UPDATE")


def downgrade() -> None:
    op.drop_index("ix_leads_tenant_id_stage", table_name="leads")
    op.drop_table("leads")
