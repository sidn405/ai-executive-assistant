"""What became of each newsletter email, and pausing a business whose list does harm

Revision ID: 0033
Revises: 0032
"""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
OLD_LIST: str = import_module("migrations.versions.0027_payments").LIST
# The operator's list, now also saying whose newsletters are paused.
LIST = OLD_LIST.replace(
    "month_cost_micros bigint", "month_cost_micros bigint, newsletters_paused boolean"
).replace(
    "  FROM public.tenants t\n",
    "    , EXISTS (SELECT 1 FROM public.newsletter_pauses w\n"
    "      WHERE w.tenant_id = t.id AND w.lifted_at IS NULL)\n"
    "  FROM public.tenants t\n",
)
SENDS, SUBSCRIPTIONS, LOG = "newsletter_sends", "newsletter_subscriptions", "platform_access_log"


def replace_list(definition: str) -> None:
    op.execute("DROP FUNCTION platform_businesses(uuid)")
    op.execute(definition)
    op.execute("REVOKE ALL ON FUNCTION platform_businesses(uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION platform_businesses(uuid) TO vea_app")


def allow(table: str, column: str, values: str) -> None:
    name = op.f(f"ck_{table}_{column}")
    op.drop_constraint(name, table)
    op.create_check_constraint(name, table, f"{column} IN ({values})")


def upgrade() -> None:
    op.add_column(SENDS, sa.Column("outcome", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_newsletter_sends_outcome"),
        SENDS,
        "outcome IN ('bounced', 'blocked', 'complained')",
    )
    allow(SENDS, "status", "'queued', 'sent', 'skipped', 'failed', 'stopped'")
    allow(SUBSCRIPTIONS, "ended_by", "'customer', 'business', 'bounce', 'complaint'")
    allow(
        LOG, "action", "'unlock', 'list', 'view', 'set_plan', 'change_plan', 'resume_newsletters'"
    )

    p = "newsletter_pauses"
    op.create_table(
        p,
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("emails", sa.Integer(), nullable=False),
        sa.Column("harmed", sa.Integer(), nullable=False),
        sa.Column("lifted_at", TIME, nullable=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", TIME, server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{p}")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f(f"fk_{p}_tenant_id")),
        sa.CheckConstraint("reason IN ('bounces', 'complaints')", name=op.f(f"ck_{p}_reason")),
    )
    op.create_index(
        "uq_newsletter_pauses_in_force",
        p,
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("lifted_at IS NULL"),
    )
    protect_tenant_table(p, grants="SELECT, INSERT, UPDATE")
    op.execute(f"CREATE POLICY platform_admin ON {p} FOR SELECT TO vea_owner USING (true)")
    replace_list(LIST)


def downgrade() -> None:
    replace_list(OLD_LIST)
    op.drop_table("newsletter_pauses")
    for table in (SENDS, SUBSCRIPTIONS):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"UPDATE {SENDS} SET status = 'skipped' WHERE status = 'stopped'")
    # The nearest that is left which nobody at the business can undo.
    op.execute(
        f"UPDATE {SUBSCRIPTIONS} SET ended_by = 'customer' "
        "WHERE ended_by IN ('bounce', 'complaint')"
    )
    for table in (SENDS, SUBSCRIPTIONS):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(f"UPDATE {LOG} SET action = 'view' WHERE action = 'resume_newsletters'")
    allow(LOG, "action", "'unlock', 'list', 'view', 'set_plan', 'change_plan'")
    allow(SUBSCRIPTIONS, "ended_by", "'customer', 'business'")
    allow(SENDS, "status", "'queued', 'sent', 'skipped', 'failed'")
    op.drop_constraint(op.f("ck_newsletter_sends_outcome"), SENDS)
    op.drop_column(SENDS, "outcome")
