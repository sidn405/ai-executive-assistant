"""Emails to customers, and the rules for those made from stored records

Revision ID: 0024
Revises: 0023
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "email_rules",
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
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
            "category IN ('appointment_confirmed', 'appointment_changed', 'appointment_reminder')",
            name=op.f("ck_email_rules_category"),
        ),
        sa.CheckConstraint("mode IN ('off', 'draft', 'send')", name=op.f("ck_email_rules_mode")),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_email_rules_tenant_id")
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_email_rules_updated_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_rules")),
        sa.UniqueConstraint(
            "tenant_id", "category", name=op.f("uq_email_rules_tenant_id_category")
        ),
    )
    op.create_table(
        "email_messages",
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="draft", nullable=False),
        sa.Column("to_email", sa.Text(), nullable=False),
        sa.Column("address_from_caller", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("appointment_id", sa.Uuid(), nullable=True),
        sa.Column("call_id", sa.Uuid(), nullable=True),
        sa.Column("held_reason", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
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
            "(status = 'sent') = (sent_at IS NOT NULL)", name=op.f("ck_email_messages_sent_at")
        ),
        sa.CheckConstraint(
            "category <> 'assistant' OR status IN ('draft', 'discarded') OR approved_by IS NOT NULL",
            name=op.f("ck_email_messages_assistant_approved"),
        ),
        sa.CheckConstraint(
            "category IN ('owner', 'assistant', 'appointment_confirmed', 'appointment_changed', 'appointment_reminder')",
            name=op.f("ck_email_messages_category"),
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'queued', 'sent', 'discarded')",
            name=op.f("ck_email_messages_status"),
        ),
        sa.CheckConstraint(
            "char_length(body) BETWEEN 1 AND 10000", name=op.f("ck_email_messages_body_length")
        ),
        sa.CheckConstraint(
            "char_length(subject) BETWEEN 1 AND 200", name=op.f("ck_email_messages_subject_length")
        ),
        sa.CheckConstraint(
            "char_length(to_email) BETWEEN 3 AND 254",
            name=op.f("ck_email_messages_to_email_length"),
        ),
        sa.ForeignKeyConstraint(
            ["approved_by"], ["users.id"], name=op.f("fk_email_messages_approved_by")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_email_messages_created_by")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "appointment_id"],
            ["appointments.tenant_id", "appointments.id"],
            name=op.f("fk_email_messages_tenant_id_appointment_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["calls.tenant_id", "calls.id"],
            name=op.f("fk_email_messages_tenant_id_call_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_email_messages_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_email_messages_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_messages")),
    )
    op.create_index(
        "ix_email_messages_tenant_id_customer_id",
        "email_messages",
        ["tenant_id", "customer_id"],
        unique=False,
    )
    op.create_index(
        "ix_email_messages_tenant_id_status",
        "email_messages",
        ["tenant_id", "status"],
        unique=False,
    )
    protect_tenant_table("email_rules", grants="SELECT, INSERT, UPDATE")
    protect_tenant_table("email_messages", grants="SELECT, INSERT, UPDATE")


def downgrade() -> None:
    op.drop_index("ix_email_messages_tenant_id_status", table_name="email_messages")
    op.drop_index("ix_email_messages_tenant_id_customer_id", table_name="email_messages")
    op.drop_table("email_messages")
    op.drop_table("email_rules")
