"""Customers and calls

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from migrations.tenancy import protect_tenant_table

# What callers said is erased when its time is up, for every business at once, so this runs with
# the owner's rights. It deletes only the messages of calls whose transcript has expired, clears
# the conversation's title (the caller's first words), and marks the call. The call record stays.
ERASE = """
CREATE FUNCTION erase_expired_call_transcripts(batch integer)
RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  WITH expired AS (
    SELECT c.id, c.tenant_id, c.conversation_id FROM public.calls c
    WHERE c.transcript_erased_at IS NULL AND c.transcript_expires_at <= now()
    ORDER BY c.transcript_expires_at
    LIMIT batch
    FOR UPDATE SKIP LOCKED
  ), erased_messages AS (
    DELETE FROM public.messages m USING expired e
    WHERE m.tenant_id = e.tenant_id AND m.conversation_id = e.conversation_id
  ), erased_titles AS (
    UPDATE public.conversations v SET title = NULL FROM expired e
    WHERE v.tenant_id = e.tenant_id AND v.id = e.conversation_id
  ), marked AS (
    UPDATE public.calls c SET transcript_erased_at = now() FROM expired e
    WHERE c.id = e.id
    RETURNING c.id
  )
  SELECT count(*)::integer FROM marked
$$
"""
# Row-level security is forced, so the owner needs these before the function can see rows.
RETENTION_TABLES = ("calls", "conversations", "messages")

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), server_default="phone", nullable=False),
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
        sa.CheckConstraint("source IN ('phone', 'manual')", name=op.f("ck_customers_source")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f("fk_customers_tenant_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_customers_tenant_id_id")),
    )
    op.create_table(
        "calls",
        sa.Column("phone_number_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("provider_call_id", sa.Text(), nullable=False),
        sa.Column("direction", sa.Text(), server_default="inbound", nullable=False),
        sa.Column("from_number", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="ringing", nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("transcript_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("transcript_erased_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint("direction IN ('inbound')", name=op.f("ck_calls_direction")),
        sa.CheckConstraint(
            "from_number IS NULL OR from_number ~ '^\\+[1-9][0-9]{6,14}$'",
            name=op.f("ck_calls_from_number"),
        ),
        sa.CheckConstraint(
            "status IN ('ringing', 'in_progress', 'completed', 'failed')",
            name=op.f("ck_calls_status"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            name=op.f("fk_calls_tenant_id_conversation_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_calls_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "phone_number_id"],
            ["phone_numbers.tenant_id", "phone_numbers.id"],
            name=op.f("fk_calls_tenant_id_phone_number_id"),
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f("fk_calls_tenant_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_calls")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_calls_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id", "provider_call_id", name=op.f("uq_calls_tenant_id_provider_call_id")
        ),
    )
    op.create_index(
        "ix_calls_tenant_id_created_at", "calls", ["tenant_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_calls_transcript_expires_at",
        "calls",
        ["transcript_expires_at"],
        unique=False,
        postgresql_where=sa.text("transcript_erased_at IS NULL"),
    )
    op.create_table(
        "customer_contacts",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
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
        sa.CheckConstraint("kind IN ('phone', 'email')", name=op.f("ck_customer_contacts_kind")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_customer_contacts_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_customer_contacts_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_contacts")),
        sa.UniqueConstraint(
            "tenant_id", "kind", "value", name=op.f("uq_customer_contacts_tenant_id_kind_value")
        ),
    )
    op.add_column(
        "assistants",
        sa.Column(
            "intake_questions",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.add_column(
        "business_profiles",
        sa.Column(
            "call_transcript_days", sa.SmallInteger(), server_default=sa.text("90"), nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_business_profiles_call_transcript_days"),
        "business_profiles",
        "call_transcript_days BETWEEN 1 AND 365",
    )
    op.create_check_constraint(
        op.f("ck_assistants_intake_questions"),
        "assistants",
        "cardinality(intake_questions) <= 10",
    )

    protect_tenant_table("customers")
    protect_tenant_table("customer_contacts")
    # A call stays on record; only what was said is erased, by the function below.
    protect_tenant_table("calls", grants="SELECT, INSERT, UPDATE")
    for table in RETENTION_TABLES:
        op.execute(f"CREATE POLICY transcript_retention ON {table} TO vea_owner USING (true)")
    op.execute(ERASE)
    op.execute("REVOKE ALL ON FUNCTION erase_expired_call_transcripts(integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION erase_expired_call_transcripts(integer) TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION erase_expired_call_transcripts(integer)")
    for table in ("conversations", "messages"):  # calls goes with its table
        op.execute(f"DROP POLICY transcript_retention ON {table}")
    op.drop_constraint(op.f("ck_assistants_intake_questions"), "assistants")
    op.drop_constraint(op.f("ck_business_profiles_call_transcript_days"), "business_profiles")
    op.drop_column("business_profiles", "call_transcript_days")
    op.drop_column("assistants", "intake_questions")
    op.drop_table("customer_contacts")
    op.drop_index(
        "ix_calls_transcript_expires_at",
        table_name="calls",
        postgresql_where=sa.text("transcript_erased_at IS NULL"),
    )
    op.drop_index("ix_calls_tenant_id_created_at", table_name="calls")
    op.drop_table("calls")
    op.drop_table("customers")
