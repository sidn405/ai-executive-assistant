"""Numbers the site buys for businesses, and how far each business is with setting up

Revision ID: 0043
Revises: 0042
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
HELD = "status IN ('buying', 'active')"

# How many bought numbers the site is paying for, across businesses. It returns only a count.
BOUGHT = """
CREATE FUNCTION bought_numbers() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT count(*)::integer FROM public.phone_numbers
  WHERE bought AND status IN ('buying', 'active')
$$
"""


def one_active(where: str) -> None:
    op.create_index(
        "uq_phone_numbers_active_e164",
        "phone_numbers",
        ["e164"],
        unique=True,
        postgresql_where=sa.text(where),
    )


def statuses(*allowed: str) -> None:
    op.drop_constraint(op.f("ck_phone_numbers_status"), "phone_numbers")
    names = ", ".join(f"'{s}'" for s in allowed)
    op.create_check_constraint(
        op.f("ck_phone_numbers_status"), "phone_numbers", f"status IN ({names})"
    )


def upgrade() -> None:
    op.add_column(
        "phone_numbers",
        sa.Column("bought", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    statuses("buying", "active", "released", "failed")
    op.drop_index("uq_phone_numbers_active_e164", table_name="phone_numbers")
    one_active(HELD)
    op.create_index(
        "uq_phone_numbers_bought",
        "phone_numbers",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text(f"bought AND {HELD}"),
    )
    op.execute(BOUGHT)
    op.execute("REVOKE ALL ON FUNCTION bought_numbers() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION bought_numbers() TO vea_app")
    op.create_table(
        "setup_steps",
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("choice", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", TIME, server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("choice IN ('done', 'later')", name=op.f("ck_setup_steps_choice")),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_setup_steps_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setup_steps")),
        sa.UniqueConstraint("tenant_id", "step", name=op.f("uq_setup_steps_tenant_id_step")),
    )
    protect_tenant_table("setup_steps")


def downgrade() -> None:
    op.drop_table("setup_steps")
    op.execute("DROP FUNCTION bought_numbers()")
    op.drop_index("uq_phone_numbers_bought", table_name="phone_numbers")
    op.drop_index("uq_phone_numbers_active_e164", table_name="phone_numbers")
    op.execute("ALTER TABLE phone_numbers NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE phone_numbers SET status = 'released' WHERE status IN ('buying', 'failed')")
    op.execute("ALTER TABLE phone_numbers FORCE ROW LEVEL SECURITY")
    one_active("status = 'active'")
    statuses("active", "released")
    op.drop_column("phone_numbers", "bought")
