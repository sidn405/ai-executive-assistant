"""The four plans, and which one each business is on

Revision ID: 0025
Revises: 0024
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

DOLLAR = 1_000_000  # in millionths
COLUMNS = (
    "key",
    "name",
    "position",
    "price_cents",
    "call_minutes",
    "chats",
    "extra_minute_cents",
    "daily_ai_limit_micros",
)
PLANS = [
    ("essential", "Essential", 1, 2999, 0, 150, None, 1 * DOLLAR),
    ("professional", "Professional", 2, 5999, 100, 200, 35, 2 * DOLLAR),
    ("executive", "Executive", 3, 12999, 300, 400, 35, 5 * DOLLAR),
    ("premier", "Premier", 4, 24999, 600, 800, 35, 10 * DOLLAR),
]


def common() -> list[sa.Column[object]]:
    now = sa.text("now()")
    return [
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
    ]


def upgrade() -> None:
    plans = op.create_table(
        "plans",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("price_cents", sa.Integer(), nullable=False),
        sa.Column("call_minutes", sa.Integer(), nullable=False),
        sa.Column("chats", sa.Integer(), nullable=False),
        sa.Column("extra_minute_cents", sa.Integer(), nullable=True),
        sa.Column("daily_ai_limit_micros", sa.BigInteger(), nullable=False),
        *common(),
        sa.CheckConstraint("price_cents >= 0", name=op.f("ck_plans_price")),
        sa.CheckConstraint("call_minutes >= 0 AND chats >= 0", name=op.f("ck_plans_allowances")),
        sa.CheckConstraint(
            "(call_minutes = 0) = (extra_minute_cents IS NULL)", name=op.f("ck_plans_extra_minute")
        ),
        sa.CheckConstraint("extra_minute_cents > 0", name=op.f("ck_plans_extra_minute_price")),
        sa.CheckConstraint("daily_ai_limit_micros > 0", name=op.f("ck_plans_daily_ai_limit")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plans")),
        sa.UniqueConstraint("key", name=op.f("uq_plans_key")),
        sa.UniqueConstraint("position", name=op.f("uq_plans_position")),
    )
    op.bulk_insert(plans, [dict(zip(COLUMNS, plan, strict=True)) for plan in PLANS])
    op.execute("GRANT SELECT ON plans TO vea_app")

    op.create_table(
        "subscriptions",
        sa.Column("plan_key", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *common(),
        sa.ForeignKeyConstraint(
            ["plan_key"], ["plans.key"], name=op.f("fk_subscriptions_plan_key")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_subscriptions_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscriptions")),
        sa.UniqueConstraint("tenant_id", name=op.f("uq_subscriptions_tenant_id")),
    )
    protect_tenant_table("subscriptions")


def downgrade() -> None:
    op.drop_table("subscriptions")
    op.drop_table("plans")
