"""Quotes, invoices, their lines and emails, and branding and numbering settings

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_settings",
        sa.Column("accent_color", sa.Text(), server_default="#0f766e", nullable=False),
        sa.Column("logo", sa.LargeBinary(), nullable=True),
        sa.Column("logo_type", sa.Text(), nullable=True),
        sa.Column("tax_label", sa.Text(), server_default="Sales tax", nullable=False),
        sa.Column("tax_rate_bp", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "quote_valid_days", sa.SmallInteger(), server_default=sa.text("30"), nullable=False
        ),
        sa.Column(
            "payment_terms_days", sa.SmallInteger(), server_default=sa.text("14"), nullable=False
        ),
        sa.Column("footer", sa.Text(), nullable=True),
        sa.Column("next_quote_number", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("next_invoice_number", sa.Integer(), server_default=sa.text("1"), nullable=False),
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
        sa.CheckConstraint(
            "accent_color ~ '^#[0-9a-f]{6}$'", name=op.f("ck_document_settings_accent_color")
        ),
        sa.CheckConstraint(
            "logo_type IN ('image/png', 'image/jpeg')", name=op.f("ck_document_settings_logo_type")
        ),
        sa.CheckConstraint(
            "(logo IS NULL) = (logo_type IS NULL)", name=op.f("ck_document_settings_logo")
        ),
        sa.CheckConstraint(
            "char_length(footer) <= 500", name=op.f("ck_document_settings_footer_length")
        ),
        sa.CheckConstraint(
            "char_length(tax_label) BETWEEN 1 AND 40", name=op.f("ck_document_settings_tax_label")
        ),
        sa.CheckConstraint(
            "next_quote_number >= 1 AND next_invoice_number >= 1",
            name=op.f("ck_document_settings_numbers"),
        ),
        sa.CheckConstraint(
            "octet_length(logo) <= 1000000", name=op.f("ck_document_settings_logo_size")
        ),
        sa.CheckConstraint(
            "payment_terms_days BETWEEN 0 AND 365",
            name=op.f("ck_document_settings_payment_terms_days"),
        ),
        sa.CheckConstraint(
            "quote_valid_days BETWEEN 1 AND 365", name=op.f("ck_document_settings_quote_valid_days")
        ),
        sa.CheckConstraint(
            "tax_rate_bp BETWEEN 0 AND 10000", name=op.f("ck_document_settings_tax_rate_bp")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_document_settings_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_settings")),
        sa.UniqueConstraint("tenant_id", name=op.f("uq_document_settings_tenant_id")),
    )
    op.create_table(
        "billing_documents",
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="draft", nullable=False),
        sa.Column("number", sa.Integer(), nullable=True),
        sa.Column("source", sa.Text(), server_default="manual", nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("quote_id", sa.Uuid(), nullable=True),
        sa.Column("call_id", sa.Uuid(), nullable=True),
        sa.Column("currency", sa.CHAR(length=3), server_default="USD", nullable=False),
        sa.Column("tax_label", sa.Text(), nullable=False),
        sa.Column("tax_rate_bp", sa.Integer(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("subtotal_cents", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("tax_cents", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("total_cents", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("issued_on", sa.Date(), nullable=True),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("due_on", sa.Date(), nullable=True),
        sa.Column("paid_on", sa.Date(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("issued_by", sa.Uuid(), nullable=True),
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
        sa.CheckConstraint(
            "(kind = 'quote' AND status IN ('draft', 'issued', 'accepted', 'declined')) OR (kind = 'invoice' AND status IN ('draft', 'issued', 'paid', 'void'))",
            name=op.f("ck_billing_documents_status"),
        ),
        sa.CheckConstraint(
            "(status = 'draft') = (issued_on IS NULL)", name=op.f("ck_billing_documents_issued_on")
        ),
        sa.CheckConstraint(
            "(status = 'draft') = (number IS NULL)",
            name=op.f("ck_billing_documents_numbered_when_issued"),
        ),
        sa.CheckConstraint(
            "(status = 'paid') = (paid_on IS NOT NULL)", name=op.f("ck_billing_documents_paid_on")
        ),
        sa.CheckConstraint("kind IN ('quote', 'invoice')", name=op.f("ck_billing_documents_kind")),
        sa.CheckConstraint(
            "quote_id IS NULL OR kind = 'invoice'",
            name=op.f("ck_billing_documents_quote_for_invoices"),
        ),
        sa.CheckConstraint(
            "source IN ('manual', 'assistant')", name=op.f("ck_billing_documents_source")
        ),
        sa.CheckConstraint(
            "char_length(notes) <= 2000", name=op.f("ck_billing_documents_notes_length")
        ),
        sa.CheckConstraint(
            "subtotal_cents >= 0 AND tax_cents >= 0 AND total_cents = subtotal_cents + tax_cents",
            name=op.f("ck_billing_documents_totals"),
        ),
        sa.CheckConstraint(
            "tax_rate_bp BETWEEN 0 AND 10000", name=op.f("ck_billing_documents_tax_rate_bp")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_billing_documents_created_by")
        ),
        sa.ForeignKeyConstraint(
            ["issued_by"], ["users.id"], name=op.f("fk_billing_documents_issued_by")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["calls.tenant_id", "calls.id"],
            name=op.f("fk_billing_documents_tenant_id_call_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_billing_documents_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "quote_id"],
            ["billing_documents.tenant_id", "billing_documents.id"],
            name=op.f("fk_billing_documents_tenant_id_quote_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_billing_documents_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_documents")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_billing_documents_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id", "kind", "number", name=op.f("uq_billing_documents_tenant_id_kind_number")
        ),
    )
    op.create_index(
        "ix_billing_documents_tenant_id_kind_status",
        "billing_documents",
        ["tenant_id", "kind", "status"],
        unique=False,
    )
    op.create_table(
        "document_lines",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("unit_price_cents", sa.BigInteger(), nullable=False),
        sa.Column("line_total_cents", sa.BigInteger(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=True),
        sa.Column("price_exception", sa.Boolean(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(description) BETWEEN 1 AND 300", name=op.f("ck_document_lines_description")
        ),
        sa.CheckConstraint("line_total_cents >= 0", name=op.f("ck_document_lines_line_total")),
        sa.CheckConstraint(
            "quantity > 0 AND quantity <= 99999", name=op.f("ck_document_lines_quantity")
        ),
        sa.CheckConstraint(
            "unit_price_cents BETWEEN 0 AND 100000000", name=op.f("ck_document_lines_unit_price")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["billing_documents.tenant_id", "billing_documents.id"],
            name=op.f("fk_document_lines_tenant_id_document_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            ["services.tenant_id", "services.id"],
            name=op.f("fk_document_lines_tenant_id_service_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_document_lines_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_lines")),
        sa.UniqueConstraint(
            "tenant_id",
            "document_id",
            "position",
            name=op.f("uq_document_lines_tenant_id_document_id_position"),
        ),
    )
    op.create_table(
        "document_sends",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("to_email", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="queued", nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status = 'sent') = (sent_at IS NOT NULL)", name=op.f("ck_document_sends_sent_at")
        ),
        sa.CheckConstraint("status IN ('queued', 'sent')", name=op.f("ck_document_sends_status")),
        sa.CheckConstraint(
            "char_length(message) <= 2000", name=op.f("ck_document_sends_message_length")
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"], ["users.id"], name=op.f("fk_document_sends_requested_by")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["billing_documents.tenant_id", "billing_documents.id"],
            name=op.f("fk_document_sends_tenant_id_document_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_document_sends_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_sends")),
    )
    op.create_index(
        "ix_document_sends_tenant_id_document_id",
        "document_sends",
        ["tenant_id", "document_id"],
        unique=False,
    )
    # The assistant drafts at most one quote a call.
    op.create_index(
        "uq_billing_documents_call_quote",
        "billing_documents",
        ["tenant_id", "call_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'quote' AND call_id IS NOT NULL"),
    )
    protect_tenant_table("document_settings", grants="SELECT, INSERT, UPDATE")
    # DELETE for drafts only, which the service enforces; issued ones are kept.
    protect_tenant_table("billing_documents")
    protect_tenant_table("document_lines")
    protect_tenant_table("document_sends", grants="SELECT, INSERT, UPDATE")


def downgrade() -> None:
    op.drop_index("ix_document_sends_tenant_id_document_id", table_name="document_sends")
    op.drop_table("document_sends")
    op.drop_table("document_lines")
    op.drop_index("ix_billing_documents_tenant_id_kind_status", table_name="billing_documents")
    op.drop_table("billing_documents")
    op.drop_table("document_settings")
