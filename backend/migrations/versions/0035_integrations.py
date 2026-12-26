"""QuickBooks and Zapier connections, and which plans include them

Revision ID: 0035
Revises: 0034
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
KINDS = "('quickbooks_invoice', 'zapier_event')"

# Zapier sends only its key, so the business has to be found from it. This gives out the id of the
# business that holds exactly that key, and nothing at all for any other.
TENANT_FOR_KEY = """
CREATE FUNCTION tenant_for_zapier_key(hash text)
RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT tenant_id FROM public.zapier_connections WHERE key_hash = hash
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


def at(name: str, *, needed: bool = False) -> sa.Column[object]:
    return sa.Column(name, TIME, nullable=not needed)


def updated() -> sa.Column[object]:
    return sa.Column("updated_at", TIME, server_default=sa.text("now()"), nullable=False)


def user(name: str, table: str) -> tuple[sa.Column[object], sa.Constraint]:
    return (
        sa.Column(name, sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint([name], ["users.id"], name=op.f(f"fk_{table}_{name}")),
    )


def check(table: str, name: str, rule: str) -> sa.Constraint:
    return sa.CheckConstraint(rule, name=op.f(f"ck_{table}_{name}"))


def unique(table: str, *columns: str) -> sa.Constraint:
    return sa.UniqueConstraint(*columns, name=op.f(f"uq_{table}_{'_'.join(columns)}"))


def upgrade() -> None:
    for name, keys in (
        ("quickbooks", "('executive', 'premier')"),
        ("zapier", "('executive', 'premier')"),
    ):
        op.add_column(
            "plans", sa.Column(name, sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        op.execute(f"UPDATE plans SET {name} = true WHERE key IN {keys}")
    name = "quickbooks_connections"
    table(
        name,
        text("mode", needed=True),
        text("company_id", needed=True),
        text("company_name", needed=True),
        sa.Column("credentials", sa.LargeBinary(), nullable=True),
        text("item_id"),
        at("connected_at", needed=True),
        *user("connected_by", name),
        at("last_sent_at"),
        text("problem"),
        at("problem_at"),
        at("lease_until"),
        updated(),
        check(name, "mode", "mode IN ('mock', 'sandbox', 'live')"),
        check(name, "company_id", "company_id ~ '^[0-9]{1,30}$'"),
        check(name, "company_name_length", "char_length(company_name) <= 200"),
        check(name, "problem_at", "(problem IS NULL) = (problem_at IS NULL)"),
        check(name, "problem", "problem IN ('signed_out')"),
        unique(name, "tenant_id"),
    )
    name = "quickbooks_customers"
    table(
        name,
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        text("quickbooks_id", needed=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f(f"fk_{name}_tenant_id_customer_id"),
        ),
        unique(name, "tenant_id", "customer_id"),
    )
    name = "quickbooks_invoices"
    table(
        name,
        sa.Column("document_id", sa.Uuid(), nullable=False),
        text("status", needed=True, default="waiting"),
        text("quickbooks_id"),
        text("payment_id"),
        text("problem"),
        text("problem_code"),
        sa.Column("refusals", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        updated(),
        check(name, "status", "status IN ('waiting', 'sent', 'failed')"),
        check(name, "failed_says_why", "status <> 'failed' OR problem IS NOT NULL"),
        check(name, "sent_has_id", "status <> 'sent' OR quickbooks_id IS NOT NULL"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["billing_documents.tenant_id", "billing_documents.id"],
            name=op.f(f"fk_{name}_tenant_id_document_id"),
        ),
        unique(name, "tenant_id", "document_id"),
    )
    op.create_index("ix_quickbooks_invoices_tenant_id_status", name, ["tenant_id", "status"])
    name = "zapier_connections"
    table(
        name,
        text("key_hash", needed=True),
        text("key_ending", needed=True),
        *user("created_by", name),
        at("last_used_at"),
        check(name, "key_hash", "key_hash ~ '^[0-9a-f]{64}$'"),
        check(name, "key_ending", "char_length(key_ending) = 4"),
        unique(name, "tenant_id"),
        unique(name, "tenant_id", "id"),
        unique(name, "key_hash"),
    )
    name = "zapier_hooks"
    table(
        name,
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        text("event", needed=True),
        text("target_url", needed=True),
        at("last_sent_at"),
        check(name, "target_url", "target_url LIKE 'https://%'"),
        check(name, "target_url_length", "char_length(target_url) <= 1000"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["zapier_connections.tenant_id", "zapier_connections.id"],
            name=op.f(f"fk_{name}_tenant_id_connection_id"),
            ondelete="CASCADE",
        ),
        unique(name, "tenant_id", "event", "target_url"),
    )
    # The function runs as the owner, which row security also binds: let it look a key up.
    op.execute(
        "CREATE POLICY key_lookup ON zapier_connections FOR SELECT TO vea_owner USING (true)"
    )
    op.execute(TENANT_FOR_KEY)
    op.execute("REVOKE ALL ON FUNCTION tenant_for_zapier_key(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION tenant_for_zapier_key(text) TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION tenant_for_zapier_key(text)")
    op.execute(f"DELETE FROM outbox_events WHERE kind IN {KINDS}")
    for name in (
        "zapier_hooks",
        "zapier_connections",
        "quickbooks_invoices",
        "quickbooks_customers",
        "quickbooks_connections",
    ):
        op.drop_table(name)
    for name in ("zapier", "quickbooks"):
        op.drop_column("plans", name)
