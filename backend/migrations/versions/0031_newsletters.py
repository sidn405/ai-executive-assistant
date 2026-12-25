"""Newsletters, who agreed to them, and how many each plan may send

Revision ID: 0031
Revises: 0030
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
KINDS = "'newsletter_batch', 'newsletter_test'"

# An unsubscribe link and a picture in an email arrive before the business is known. Each of these
# returns only which business (and row) it belongs to, and nothing for anything unknown.
FOR_LINK = """
CREATE FUNCTION subscription_for_unsubscribe_link(given text)
RETURNS TABLE (tenant_id uuid, subscription_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT s.tenant_id, s.id FROM public.newsletter_subscriptions s WHERE s.token = given
$$
"""
FOR_FILES = """
CREATE FUNCTION newsletter_for_files(given text)
RETURNS TABLE (tenant_id uuid, newsletter_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT n.tenant_id, n.id FROM public.newsletters n WHERE n.files_token = given
$$
"""


def text(name: str, *, null: bool = False, default: str | None = None) -> sa.Column[object]:
    return sa.Column(name, sa.Text(), server_default=default, nullable=null)


def common(table: str) -> list[sa.Column[object] | sa.Constraint]:
    return [
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", TIME, server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id")),
    ]


def updated() -> sa.Column[object]:
    return sa.Column("updated_at", TIME, server_default=sa.text("now()"), nullable=False)


def user(table: str, column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([column], ["users.id"], name=op.f(f"fk_{table}_{column}"))


def check(table: str, name: str, rule: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(rule, name=op.f(f"ck_{table}_{name}"))


def unique(table: str, *columns: str) -> sa.UniqueConstraint:
    return sa.UniqueConstraint(*columns, name=op.f(f"uq_{table}_{'_'.join(columns)}"))


def upgrade() -> None:
    op.add_column(
        "plans", sa.Column("newsletter_emails", sa.Integer(), server_default="0", nullable=False)
    )
    op.create_check_constraint(
        op.f("ck_plans_newsletter_emails"), "plans", "newsletter_emails >= 0"
    )
    for plan, emails in (("professional", 1000), ("executive", 5000), ("premier", 10000)):
        op.execute(f"UPDATE plans SET newsletter_emails = {emails} WHERE key = '{plan}'")

    s = "newsletter_subscriptions"
    op.create_table(
        s,
        text("email"),
        text("token"),
        text("status", default="agreed"),
        text("how"),
        sa.Column("agreed_at", TIME, nullable=False),
        sa.Column("recorded_by", sa.Uuid(), nullable=True),
        sa.Column("ended_at", TIME, nullable=True),
        text("ended_by", null=True),
        updated(),
        *common(s),
        unique(s, "tenant_id", "id"),
        unique(s, "tenant_id", "email"),
        unique(s, "token"),
        check(s, "status", "status IN ('agreed', 'ended')"),
        check(s, "ended_by", "ended_by IN ('customer', 'business')"),
        check(
            s,
            "ended",
            "(status = 'ended') = (ended_at IS NOT NULL) "
            "AND (ended_at IS NULL) = (ended_by IS NULL)",
        ),
        check(s, "how_length", "char_length(how) BETWEEN 1 AND 200"),
        user(s, "recorded_by"),
    )
    # Never deleted: an address that asked to stop must stay known.
    protect_tenant_table(s, grants="SELECT, INSERT, UPDATE")

    n = "newsletters"
    op.create_table(
        n,
        text("kind"),
        text("status", default="draft"),
        text("subject"),
        text("heading"),
        text("body"),
        text("button_label", null=True),
        text("button_url", null=True),
        sa.Column("picture", sa.LargeBinary(), nullable=True),
        text("picture_text", null=True),
        text("files_token"),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", TIME, nullable=True),
        sa.Column("finished_at", TIME, nullable=True),
        updated(),
        *common(n),
        unique(n, "tenant_id", "id"),
        unique(n, "files_token"),
        check(n, "kind", "kind IN ('newsletter', 'flyer')"),
        check(n, "status", "status IN ('draft', 'sending', 'sent')"),
        check(
            n,
            "approved",
            "(status = 'draft') = (approved_by IS NULL) "
            "AND (approved_by IS NULL) = (approved_at IS NULL)",
        ),
        check(n, "finished", "(status = 'sent') = (finished_at IS NOT NULL)"),
        check(n, "subject_length", "char_length(subject) BETWEEN 1 AND 200"),
        check(n, "heading_length", "char_length(heading) BETWEEN 1 AND 200"),
        check(n, "body_length", "char_length(body) BETWEEN 1 AND 10000"),
        check(n, "button", "(button_label IS NULL) = (button_url IS NULL)"),
        check(n, "picture", "(picture IS NULL) = (picture_text IS NULL)"),
        check(n, "picture_size", "octet_length(picture) <= 2000000"),
        user(n, "created_by"),
        user(n, "approved_by"),
    )
    op.create_index("ix_newsletters_tenant_id_created_at", n, ["tenant_id", "created_at"])
    protect_tenant_table(n)

    e = "newsletter_sends"
    op.create_table(
        e,
        sa.Column("newsletter_id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("batch", sa.SmallInteger(), nullable=False),
        text("status", default="queued"),
        sa.Column("sent_at", TIME, nullable=True),
        *common(e),
        sa.ForeignKeyConstraint(
            ["tenant_id", "newsletter_id"],
            ["newsletters.tenant_id", "newsletters.id"],
            name=op.f("fk_newsletter_sends_tenant_id_newsletter_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "subscription_id"],
            ["newsletter_subscriptions.tenant_id", "newsletter_subscriptions.id"],
            name=op.f("fk_newsletter_sends_tenant_id_subscription_id"),
        ),
        unique(e, "tenant_id", "newsletter_id", "subscription_id"),
        check(e, "status", "status IN ('queued', 'sent', 'skipped', 'failed')"),
        check(e, "sent_at", "(status = 'sent') = (sent_at IS NOT NULL)"),
    )
    op.create_index("ix_newsletter_sends_tenant_id_created_at", e, ["tenant_id", "created_at"])
    # What was sent counts towards the plan's limit, so it can't be deleted.
    protect_tenant_table(e, grants="SELECT, INSERT, UPDATE")

    for table, name, function, signature in (
        (s, "link_lookup", FOR_LINK, "subscription_for_unsubscribe_link(text)"),
        (n, "files_lookup", FOR_FILES, "newsletter_for_files(text)"),
    ):
        # The application role is unaffected: it still sees only its own business's rows.
        op.execute(f"CREATE POLICY {name} ON {table} FOR SELECT TO vea_owner USING (true)")
        op.execute(function)
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION newsletter_for_files(text)")
    op.execute("DROP FUNCTION subscription_for_unsubscribe_link(text)")
    op.execute(f"DELETE FROM outbox_events WHERE kind IN ({KINDS})")
    op.drop_table("newsletter_sends")
    op.drop_table("newsletters")
    op.drop_table("newsletter_subscriptions")
    op.drop_constraint(op.f("ck_plans_newsletter_emails"), "plans")
    op.drop_column("plans", "newsletter_emails")
