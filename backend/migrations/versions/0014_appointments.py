"""Appointments, which the database keeps from overlapping

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from migrations.tenancy import protect_tenant_table

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # For "tenant_id WITH =" in the exclusion constraint. A trusted extension.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.create_unique_constraint(op.f("uq_services_tenant_id_id"), "services", ["tenant_id", "id"])
    op.create_table(
        "appointments",
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("service_id", sa.Uuid(), nullable=True),
        sa.Column("call_id", sa.Uuid(), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("held_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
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
        postgresql.ExcludeConstraint(
            (sa.column("tenant_id"), "="),
            (sa.text("tstzrange(starts_at, held_until)"), "&&"),
            where=sa.text("status IN ('pending', 'confirmed')"),
            using="gist",
            name="appointments_no_overlap",
        ),
        sa.CheckConstraint(
            "source IN ('assistant', 'manual')", name=op.f("ck_appointments_source")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'declined', 'cancelled')",
            name=op.f("ck_appointments_status"),
        ),
        sa.CheckConstraint("char_length(notes) <= 2000", name=op.f("ck_appointments_notes_length")),
        sa.CheckConstraint(
            "char_length(title) BETWEEN 1 AND 200", name=op.f("ck_appointments_title_length")
        ),
        sa.CheckConstraint("ends_at > starts_at", name=op.f("ck_appointments_times")),
        sa.CheckConstraint("held_until >= ends_at", name=op.f("ck_appointments_held_until")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_appointments_created_by")
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"], ["users.id"], name=op.f("fk_appointments_decided_by")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["calls.tenant_id", "calls.id"],
            name=op.f("fk_appointments_tenant_id_call_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_appointments_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            ["services.tenant_id", "services.id"],
            name=op.f("fk_appointments_tenant_id_service_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_appointments_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_appointments")),
    )
    op.create_index(
        "ix_appointments_tenant_id_starts_at",
        "appointments",
        ["tenant_id", "starts_at"],
        unique=False,
    )
    op.add_column(
        "business_profiles",
        sa.Column("buffer_minutes", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "business_profiles",
        sa.Column(
            "booking_days_ahead", sa.SmallInteger(), server_default=sa.text("30"), nullable=False
        ),
    )
    # No DELETE: appointments are cancelled or declined, and kept.
    protect_tenant_table("appointments", grants="SELECT, INSERT, UPDATE")


def downgrade() -> None:
    op.drop_column("business_profiles", "booking_days_ahead")
    op.drop_column("business_profiles", "buffer_minutes")
    op.drop_index("ix_appointments_tenant_id_starts_at", table_name="appointments")
    op.drop_table("appointments")
    op.drop_constraint(op.f("uq_services_tenant_id_id"), "services", type_="unique")
    op.execute("DROP EXTENSION IF EXISTS btree_gist")
