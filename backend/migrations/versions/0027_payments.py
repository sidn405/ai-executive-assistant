"""Paid subscriptions: what the payment provider says, extra minutes, and an hourly check

Revision ID: 0027
Revises: 0026
"""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

OLD_LIST: str = import_module("migrations.versions.0026_platform_admin").LIST
# The operator's list, now also saying who pays and whether their plan is in force.
LIST = OLD_LIST.replace("plan_key text,", "plan_key text, plan_status text, pays boolean,").replace(
    "s.plan_key,", "s.plan_key, s.status, s.provider_subscription_id IS NOT NULL,"
)
CHECKS = """
CREATE FUNCTION queue_billing_checks() RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  WITH queued AS (
    INSERT INTO public.outbox_events (tenant_id, kind, payload, dedupe_key)
    SELECT s.tenant_id, 'billing_check', '{}'::jsonb, 'hourly' FROM public.subscriptions s
    WHERE s.status <> 'ended'
    ON CONFLICT (tenant_id, kind, dedupe_key) DO UPDATE
      SET status = 'pending', attempts = 0, available_at = now(), locked_until = NULL,
          last_error = NULL
      WHERE public.outbox_events.status IN ('done', 'failed')
    RETURNING 1
  )
  SELECT count(*)::integer FROM queued
$$
"""
KINDS = "'billing_check', 'billing_sync', 'billing_email', 'extra_minutes'"
TIME = sa.DateTime(timezone=True)


def replace_list(definition: str) -> None:
    op.execute("DROP FUNCTION platform_businesses(uuid)")
    op.execute(definition)
    op.execute("REVOKE ALL ON FUNCTION platform_businesses(uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION platform_businesses(uuid) TO vea_app")


def common() -> list[sa.Column[object]]:
    return [
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", TIME, server_default=sa.text("now()"), nullable=False),
    ]


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("plan_required", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    for column in (
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("past_due_since", TIME, nullable=True),
        sa.Column("provider_subscription_id", sa.Text(), nullable=True),
        sa.Column("price_cents", sa.Integer(), nullable=True),
        sa.Column("period_starts_at", TIME, nullable=True),
        sa.Column("period_ends_at", TIME, nullable=True),
        sa.Column("ends_at", TIME, nullable=True),
        sa.Column("next_plan_key", sa.Text(), nullable=True),
        sa.Column("extra_minutes_cap", sa.Integer(), nullable=True),
    ):
        op.add_column("subscriptions", column)
    op.create_foreign_key(
        op.f("fk_subscriptions_next_plan_key"), "subscriptions", "plans", ["next_plan_key"], ["key"]
    )
    op.create_unique_constraint(
        op.f("uq_subscriptions_provider_subscription_id"),
        "subscriptions",
        ["provider_subscription_id"],
    )
    for name, rule in (
        ("status", "status IN ('active', 'past_due', 'ended')"),
        ("past_due", "(status = 'past_due') = (past_due_since IS NOT NULL)"),
        ("provider_price", "(provider_subscription_id IS NULL) = (price_cents IS NULL)"),
        ("extra_minutes_cap", "extra_minutes_cap >= 0"),
    ):
        op.create_check_constraint(op.f(f"ck_subscriptions_{name}"), "subscriptions", rule)

    op.create_table(
        "billing_accounts",
        sa.Column("customer_id", sa.Text(), nullable=False),
        *common(),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_billing_accounts_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_accounts")),
        sa.UniqueConstraint("tenant_id", name=op.f("uq_billing_accounts_tenant_id")),
        sa.UniqueConstraint("customer_id", name=op.f("uq_billing_accounts_customer_id")),
    )
    protect_tenant_table("billing_accounts", grants="SELECT, INSERT")

    op.create_table(
        "extra_minute_charges",
        sa.Column("provider_subscription_id", sa.Text(), nullable=False),
        sa.Column("period_starts_at", TIME, nullable=False),
        sa.Column("period_ends_at", TIME, nullable=False),
        sa.Column("included_minutes", sa.Integer(), nullable=False),
        sa.Column("cap", sa.Integer(), nullable=True),
        sa.Column("minute_cents", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("extra_minutes", sa.Integer(), nullable=True),
        sa.Column("provider_item_id", sa.Text(), nullable=True),
        sa.Column("updated_at", TIME, server_default=sa.text("now()"), nullable=False),
        *common(),
        sa.CheckConstraint(
            "status IN ('pending', 'charged', 'nothing')",
            name=op.f("ck_extra_minute_charges_status"),
        ),
        sa.CheckConstraint(
            "(status = 'charged') = (provider_item_id IS NOT NULL)",
            name=op.f("ck_extra_minute_charges_charged"),
        ),
        sa.CheckConstraint(
            "extra_minutes >= 0", name=op.f("ck_extra_minute_charges_extra_minutes")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_extra_minute_charges_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extra_minute_charges")),
        sa.UniqueConstraint(
            "tenant_id",
            "provider_subscription_id",
            "period_starts_at",
            name="uq_extra_minute_charges_period",
        ),
    )
    protect_tenant_table("extra_minute_charges", grants="SELECT, INSERT, UPDATE")

    replace_list(LIST)
    op.execute(CHECKS)
    op.execute("REVOKE ALL ON FUNCTION queue_billing_checks() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION queue_billing_checks() TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION queue_billing_checks()")
    replace_list(OLD_LIST)
    op.execute(f"DELETE FROM outbox_events WHERE kind IN ({KINDS})")
    op.drop_table("extra_minute_charges")
    op.drop_table("billing_accounts")
    for name in ("status", "past_due", "provider_price", "extra_minutes_cap"):
        op.drop_constraint(op.f(f"ck_subscriptions_{name}"), "subscriptions")
    for column in (
        "extra_minutes_cap",
        "next_plan_key",
        "ends_at",
        "period_ends_at",
        "period_starts_at",
        "price_cents",
        "provider_subscription_id",
        "past_due_since",
        "status",
    ):
        op.drop_column("subscriptions", column)
    op.drop_column("tenants", "plan_required")
