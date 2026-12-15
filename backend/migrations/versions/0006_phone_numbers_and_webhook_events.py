"""Phone numbers and webhook events

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

# Calls arrive before the business is known. This returns only which business owns an active
# number: nothing else about it, and nothing at all for an unknown number.
TENANT_FOR_NUMBER = """
CREATE FUNCTION tenant_for_number(number text)
RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT tenant_id FROM public.phone_numbers WHERE e164 = number AND status = 'active'
$$
"""

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "webhook_events",
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("event_key", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_events")),
        sa.UniqueConstraint(
            "provider", "event_key", name=op.f("uq_webhook_events_provider_event_key")
        ),
    )
    op.create_table(
        "phone_numbers",
        sa.Column("e164", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), server_default="twilio", nullable=False),
        sa.Column("provider_sid", sa.Text(), nullable=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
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
        sa.CheckConstraint("e164 ~ '^\\+[1-9][0-9]{6,14}$'", name=op.f("ck_phone_numbers_e164")),
        sa.CheckConstraint("provider IN ('twilio')", name=op.f("ck_phone_numbers_provider")),
        sa.CheckConstraint(
            "status IN ('active', 'released')", name=op.f("ck_phone_numbers_status")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_phone_numbers_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_phone_numbers")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_phone_numbers_tenant_id_id")),
    )
    op.create_index(
        "uq_phone_numbers_active_e164",
        "phone_numbers",
        ["e164"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    # Numbers are released, not deleted, so past calls keep their number.
    protect_tenant_table("phone_numbers", grants="SELECT, INSERT, UPDATE")
    # A record of what was acted on, so the application cannot change it.
    op.execute("GRANT SELECT, INSERT ON webhook_events TO vea_app")
    # Row-level security is forced, so even the owner needs a policy before the function can read.
    # The application role is unaffected: it still sees only its own business's numbers.
    op.execute("CREATE POLICY number_lookup ON phone_numbers FOR SELECT TO vea_owner USING (true)")
    op.execute(TENANT_FOR_NUMBER)
    op.execute("REVOKE ALL ON FUNCTION tenant_for_number(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION tenant_for_number(text) TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION tenant_for_number(text)")
    op.drop_index(
        "uq_phone_numbers_active_e164",
        table_name="phone_numbers",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_table("phone_numbers")
    op.drop_table("webhook_events")
