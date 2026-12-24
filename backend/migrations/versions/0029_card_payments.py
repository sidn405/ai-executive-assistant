"""Customers pay invoices by card: the business's account, links, payments, and their email

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
MODES = "mode IN ('mock', 'test', 'live')"
KINDS = "'payment_sync', 'payment_email'"
OLD_CATEGORIES = (
    "'owner', 'assistant', 'appointment_confirmed', 'appointment_changed', 'appointment_reminder'"
)
APPROVED = "status IN ('draft', 'discarded') OR approved_by IS NOT NULL"

# A payment link and a notice from the provider arrive before the business is known. Each of these
# returns only which business (and invoice) it belongs to, and nothing for anything unknown.
FOR_LINK = """
CREATE FUNCTION invoice_for_payment_link(given text)
RETURNS TABLE (tenant_id uuid, document_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT l.tenant_id, l.document_id FROM public.payment_links l WHERE l.token = given
$$
"""
FOR_ACCOUNT = """
CREATE FUNCTION tenant_for_payment_account(given text)
RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT a.tenant_id FROM public.payment_accounts a WHERE a.account_id = given
$$
"""


def common() -> list[sa.Column[object]]:
    return [
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", TIME, server_default=sa.text("now()"), nullable=False),
    ]


def keys(table: str, *, document: bool) -> list[sa.Constraint]:
    found: list[sa.Constraint] = [
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id")),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
    ]
    if document:
        found.append(
            sa.ForeignKeyConstraint(
                ["tenant_id", "document_id"],
                ["billing_documents.tenant_id", "billing_documents.id"],
                name=op.f(f"fk_{table}_tenant_id_document_id"),
            )
        )
    return found


def flag(name: str, default: bool) -> sa.Column[bool]:
    return sa.Column(
        name, sa.Boolean(), server_default=sa.true() if default else sa.false(), nullable=False
    )


def email_rules(categories: str, waiting: str) -> None:
    for name in ("category", "assistant_approved"):
        op.drop_constraint(op.f(f"ck_email_messages_{name}"), "email_messages")
    op.create_check_constraint(
        op.f("ck_email_messages_category"), "email_messages", f"category IN ({categories})"
    )
    op.create_check_constraint(
        op.f("ck_email_messages_assistant_approved"),
        "email_messages",
        f"category NOT IN ({waiting}) OR {APPROVED}",
    )


def upgrade() -> None:
    op.create_table(
        "payment_accounts",
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        flag("submitted", False),
        flag("ready", False),
        flag("enabled", True),
        sa.Column("updated_at", TIME, server_default=sa.text("now()"), nullable=False),
        *common(),
        sa.CheckConstraint(MODES, name=op.f("ck_payment_accounts_mode")),
        *keys("payment_accounts", document=False),
        sa.UniqueConstraint("tenant_id", "mode", name=op.f("uq_payment_accounts_tenant_id_mode")),
        sa.UniqueConstraint("account_id", name=op.f("uq_payment_accounts_account_id")),
    )
    protect_tenant_table("payment_accounts", grants="SELECT, INSERT, UPDATE")

    op.create_table(
        "payment_links",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("token", sa.Text(), nullable=False),
        *common(),
        sa.CheckConstraint("char_length(token) >= 40", name=op.f("ck_payment_links_token_length")),
        *keys("payment_links", document=True),
        sa.UniqueConstraint(
            "tenant_id", "document_id", name=op.f("uq_payment_links_tenant_id_document_id")
        ),
        sa.UniqueConstraint("token", name=op.f("uq_payment_links_token")),
    )
    protect_tenant_table("payment_links", grants="SELECT, INSERT")

    op.create_table(
        "invoice_payments",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("payment_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="open", nullable=False),
        sa.Column("currency", sa.CHAR(3), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("fee_cents", sa.BigInteger(), nullable=False),
        sa.Column("refunded_cents", sa.BigInteger(), server_default="0", nullable=False),
        flag("disputed", False),
        flag("unexpected", False),
        sa.Column("paid_at", TIME, nullable=True),
        sa.Column("updated_at", TIME, server_default=sa.text("now()"), nullable=False),
        *common(),
        sa.CheckConstraint(MODES, name=op.f("ck_invoice_payments_mode")),
        sa.CheckConstraint(
            "status IN ('open', 'processing', 'paid', 'expired')",
            name=op.f("ck_invoice_payments_status"),
        ),
        sa.CheckConstraint(
            "(status = 'paid') = (paid_at IS NOT NULL)", name=op.f("ck_invoice_payments_paid_at")
        ),
        sa.CheckConstraint("amount_cents > 0", name=op.f("ck_invoice_payments_amount")),
        sa.CheckConstraint(
            "fee_cents >= 0 AND fee_cents < amount_cents", name=op.f("ck_invoice_payments_fee")
        ),
        sa.CheckConstraint(
            "refunded_cents BETWEEN 0 AND amount_cents", name=op.f("ck_invoice_payments_refunded")
        ),
        *keys("invoice_payments", document=True),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_invoice_payments_tenant_id_id")),
        sa.UniqueConstraint("session_id", name=op.f("uq_invoice_payments_session_id")),
    )
    for column in ("document_id", "payment_id"):
        op.create_index(
            f"ix_invoice_payments_tenant_id_{column}", "invoice_payments", ["tenant_id", column]
        )
    protect_tenant_table("invoice_payments", grants="SELECT, INSERT, UPDATE")

    for table, name, function, signature in (
        ("payment_links", "link_lookup", FOR_LINK, "invoice_for_payment_link(text)"),
        ("payment_accounts", "account_lookup", FOR_ACCOUNT, "tenant_for_payment_account(text)"),
    ):
        # The application role is unaffected: it still sees only its own business's rows.
        op.execute(f"CREATE POLICY {name} ON {table} FOR SELECT TO vea_owner USING (true)")
        op.execute(function)
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO vea_app")

    op.add_column("billing_documents", flag("paid_online", False))
    op.create_check_constraint(
        op.f("ck_billing_documents_paid_online"),
        "billing_documents",
        "NOT paid_online OR status = 'paid'",
    )
    email_rules(f"{OLD_CATEGORIES}, 'payment_link'", "'assistant', 'payment_link'")


def downgrade() -> None:
    # Drafts of payment links make no sense without the links, and the old rules refuse them.
    op.execute("ALTER TABLE email_messages NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM email_messages WHERE category = 'payment_link'")
    op.execute("ALTER TABLE email_messages FORCE ROW LEVEL SECURITY")
    email_rules(OLD_CATEGORIES, "'assistant'")
    op.drop_constraint(op.f("ck_billing_documents_paid_online"), "billing_documents")
    op.drop_column("billing_documents", "paid_online")
    op.execute("DROP FUNCTION tenant_for_payment_account(text)")
    op.execute("DROP FUNCTION invoice_for_payment_link(text)")
    op.execute(f"DELETE FROM outbox_events WHERE kind IN ({KINDS})")
    op.drop_table("invoice_payments")
    op.drop_table("payment_links")
    op.drop_table("payment_accounts")
