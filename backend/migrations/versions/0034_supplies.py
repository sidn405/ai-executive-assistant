"""Suppliers, supplies and the orders to them, and which plans include them

Revision ID: 0034
Revises: 0033
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import CITEXT

from migrations.tenancy import protect_tenant_table

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
QUANTITY = sa.Numeric(7, 2)

# One job a day for each business with a supply due by its own calendar. The job reads what is due
# itself. It returns a count and writes only a date, so it can look across businesses safely.
QUEUE = """
CREATE FUNCTION queue_supplies(at timestamptz) RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  WITH today AS (
    SELECT p.tenant_id, (at AT TIME ZONE z.name)::date AS day
    FROM public.business_profiles p
    JOIN pg_catalog.pg_timezone_names z ON z.name = p.timezone
    WHERE p.tenant_id IN (
      SELECT s.tenant_id FROM public.supplies s
      WHERE s.next_on <= (at AT TIME ZONE 'UTC')::date + 1
    )
  ), queued AS (
    INSERT INTO public.outbox_events (tenant_id, kind, payload, dedupe_key)
    SELECT t.tenant_id, 'supplies_due', '{}'::jsonb, t.day::text
    FROM today t
    WHERE EXISTS (
      SELECT 1 FROM public.supplies s WHERE s.tenant_id = t.tenant_id AND s.next_on <= t.day
    )
    ON CONFLICT (tenant_id, kind, dedupe_key) DO NOTHING
    RETURNING 1
  )
  SELECT count(*)::integer FROM queued
$$
"""


def table(name: str, *parts: sa.Column[object] | sa.Constraint) -> None:
    op.create_table(
        name,
        *[p for p in parts if isinstance(p, sa.Column)],
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", TIME, server_default=sa.text("now()"), nullable=False),
        *[p for p in parts if not isinstance(p, sa.Column)],
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f(f"fk_{name}_tenant_id")),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
    )
    protect_tenant_table(name)


def text(name: str, *, needed: bool = False, default: str | None = None) -> sa.Column[object]:
    return sa.Column(name, sa.Text(), nullable=not needed, server_default=default)


def user(name: str, table: str) -> tuple[sa.Column[object], sa.Constraint]:
    return (
        sa.Column(name, sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint([name], ["users.id"], name=op.f(f"fk_{table}_{name}")),
    )


def updated() -> sa.Column[object]:
    return sa.Column("updated_at", TIME, server_default=sa.text("now()"), nullable=False)


def check(table: str, name: str, rule: str) -> sa.Constraint:
    return sa.CheckConstraint(rule, name=op.f(f"ck_{table}_{name}"))


def upgrade() -> None:
    op.add_column(
        "plans", sa.Column("supplies", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.execute("UPDATE plans SET supplies = true WHERE key IN ('executive', 'premier')")
    table(
        "suppliers",
        text("name", needed=True),
        text("order_by", needed=True),
        sa.Column("email", CITEXT(), nullable=True),
        text("phone"),
        text("website"),
        text("account_number"),
        text("notes"),
        *user("created_by", "suppliers"),
        updated(),
        check("suppliers", "order_by", "order_by IN ('email', 'phone', 'online')"),
        check("suppliers", "name_length", "char_length(name) BETWEEN 1 AND 200"),
        check("suppliers", "notes_length", "char_length(notes) <= 2000"),
        check(
            "suppliers",
            "contact",
            "CASE order_by WHEN 'email' THEN email IS NOT NULL WHEN 'phone' THEN phone IS NOT NULL "
            "ELSE website IS NOT NULL END",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_suppliers_tenant_id_id")),
    )
    table(
        "supplies",
        sa.Column("supplier_id", sa.Uuid(), nullable=False),
        text("name", needed=True),
        sa.Column("quantity", QUANTITY, nullable=False),
        text("unit"),
        text("link"),
        text("every"),
        sa.Column("every_count", sa.SmallInteger(), nullable=True),
        sa.Column("starts_on", sa.Date(), nullable=True),
        sa.Column("next_on", sa.Date(), nullable=True),
        *user("created_by", "supplies"),
        updated(),
        check("supplies", "name_length", "char_length(name) BETWEEN 1 AND 200"),
        check("supplies", "quantity", "quantity > 0 AND quantity <= 99999"),
        check("supplies", "every", "every IN ('week', 'month')"),
        check("supplies", "every_count", "every_count BETWEEN 1 AND 52"),
        check(
            "supplies",
            "schedule",
            "(every IS NULL) = (every_count IS NULL) AND (every IS NULL) = (starts_on IS NULL) "
            "AND (every IS NULL) = (next_on IS NULL)",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "supplier_id"],
            ["suppliers.tenant_id", "suppliers.id"],
            name=op.f("fk_supplies_tenant_id_supplier_id"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_supplies_tenant_id_id")),
    )
    op.create_index("ix_supplies_tenant_id_supplier_id", "supplies", ["tenant_id", "supplier_id"])
    op.create_index(
        "ix_supplies_next_on",
        "supplies",
        ["next_on"],
        postgresql_where=sa.text("next_on IS NOT NULL"),
    )
    table(
        "supply_orders",
        sa.Column("supplier_id", sa.Uuid(), nullable=True),
        text("supplier_name", needed=True),
        text("source", needed=True, default="manual"),
        text("status", needed=True, default="draft"),
        text("note"),
        text("order_by"),
        text("contact"),
        text("subject"),
        text("body"),
        *user("created_by", "supply_orders"),
        *user("approved_by", "supply_orders"),
        sa.Column("approved_at", TIME, nullable=True),
        sa.Column("ordered_at", TIME, nullable=True),
        updated(),
        check("supply_orders", "source", "source IN ('manual', 'schedule')"),
        check("supply_orders", "order_by", "order_by IN ('email', 'phone', 'online')"),
        check(
            "supply_orders",
            "status",
            "status IN ('draft', 'queued', 'ordered', 'failed', 'discarded')",
        ),
        check(
            "supply_orders",
            "approved",
            "(status IN ('queued', 'ordered', 'failed')) = "
            "(approved_by IS NOT NULL AND approved_at IS NOT NULL AND order_by IS NOT NULL "
            "AND contact IS NOT NULL)",
        ),
        check(
            "supply_orders",
            "email",
            "(order_by IS NOT DISTINCT FROM 'email') = (subject IS NOT NULL AND body IS NOT NULL)",
        ),
        check(
            "supply_orders", "queued", "status NOT IN ('queued', 'failed') OR order_by = 'email'"
        ),
        check("supply_orders", "ordered_at", "(status = 'ordered') = (ordered_at IS NOT NULL)"),
        check(
            "supply_orders",
            "supplier",
            "supplier_id IS NOT NULL OR status NOT IN ('draft', 'queued')",
        ),
        check("supply_orders", "note_length", "char_length(note) <= 2000"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "supplier_id"],
            ["suppliers.tenant_id", "suppliers.id"],
            name=op.f("fk_supply_orders_tenant_id_supplier_id"),
            ondelete="SET NULL (supplier_id)",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_supply_orders_tenant_id_id")),
    )
    op.create_index("ix_supply_orders_tenant_id_status", "supply_orders", ["tenant_id", "status"])
    table(
        "supply_order_lines",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("supply_id", sa.Uuid(), nullable=True),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        text("name", needed=True),
        sa.Column("quantity", QUANTITY, nullable=False),
        text("unit"),
        text("link"),
        check("supply_order_lines", "name_length", "char_length(name) BETWEEN 1 AND 200"),
        check("supply_order_lines", "quantity", "quantity > 0 AND quantity <= 99999"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["supply_orders.tenant_id", "supply_orders.id"],
            name=op.f("fk_supply_order_lines_tenant_id_order_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "supply_id"],
            ["supplies.tenant_id", "supplies.id"],
            name=op.f("fk_supply_order_lines_tenant_id_supply_id"),
            ondelete="SET NULL (supply_id)",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "order_id",
            "position",
            name=op.f("uq_supply_order_lines_tenant_id_order_id_position"),
        ),
    )
    op.create_index(
        "ix_supply_order_lines_tenant_id_supply_id",
        "supply_order_lines",
        ["tenant_id", "supply_id"],
    )
    # The function runs as the owner, which row security also binds: let it read which supplies
    # are due. It can't change them.
    op.execute("CREATE POLICY supply_sweep ON supplies FOR SELECT TO vea_owner USING (true)")
    op.execute(QUEUE)
    op.execute("REVOKE ALL ON FUNCTION queue_supplies(timestamptz) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION queue_supplies(timestamptz) TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION queue_supplies(timestamptz)")
    op.execute("DELETE FROM outbox_events WHERE kind IN ('supplies_due', 'supply_order')")
    for name in ("supply_order_lines", "supply_orders", "supplies", "suppliers"):
        op.drop_table(name)
    op.drop_column("plans", "supplies")
