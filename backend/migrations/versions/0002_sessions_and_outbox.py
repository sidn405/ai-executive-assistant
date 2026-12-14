"""Sign-in sessions, email links and the background work outbox

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from migrations.tenancy import TENANT, protect_tenant_table

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

FUNCTIONS = (
    "claim_outbox_events(integer, interval, integer)",
    "finish_outbox_event(uuid, integer, integer, text)",
)

# Takes due work, plus work whose worker died before finishing. SKIP LOCKED lets several
# workers run without taking the same event.
CLAIM = """
CREATE FUNCTION claim_outbox_events(batch integer, lease interval, max_attempts integer)
RETURNS TABLE (id uuid, tenant_id uuid, kind text, payload jsonb, attempts integer)
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  UPDATE public.outbox_events
  SET status = 'failed', payload = '{}', last_error = 'worker stopped', locked_until = NULL
  WHERE status = 'processing' AND locked_until < now()
    AND outbox_events.attempts >= max_attempts;

  UPDATE public.outbox_events e
  SET status = 'processing', attempts = e.attempts + 1, locked_until = now() + lease
  WHERE e.id IN (
    SELECT o.id FROM public.outbox_events o
    WHERE (o.status = 'pending' AND o.available_at <= now())
       OR (o.status = 'processing' AND o.locked_until < now() AND o.attempts < max_attempts)
    ORDER BY o.available_at
    LIMIT batch
    FOR UPDATE SKIP LOCKED
  )
  RETURNING e.id, e.tenant_id, e.kind, e.payload, e.attempts;
$$
"""

# `attempt` must match, so a worker that lost its lease cannot overwrite a newer attempt.
# Finished events drop their payload, which can hold personal data.
FINISH = """
CREATE FUNCTION finish_outbox_event(event_id uuid, attempt integer, max_attempts integer, error text)
RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  UPDATE public.outbox_events
  SET status = CASE WHEN error IS NULL THEN 'done'
                    WHEN attempts >= max_attempts THEN 'failed' ELSE 'pending' END,
      payload = CASE WHEN error IS NULL OR attempts >= max_attempts THEN '{}' ELSE payload END,
      available_at = now() + least(interval '1 hour', interval '5 seconds' * 2 ^ attempts),
      locked_until = NULL,
      last_error = error
  WHERE id = event_id AND status = 'processing' AND attempts = attempt;
$$
"""


def upgrade() -> None:
    op.create_table(
        "email_tokens",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("purpose IN ('verify', 'reset')", name=op.f("ck_email_tokens_purpose")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_email_tokens_user_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_email_tokens_token_hash")),
    )
    op.create_index(op.f("ix_email_tokens_user_id"), "email_tokens", ["user_id"], unique=False)
    op.create_table(
        "outbox_events",
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'done', 'failed')",
            name=op.f("ck_outbox_events_status"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_outbox_events_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbox_events")),
        sa.UniqueConstraint(
            "tenant_id",
            "kind",
            "dedupe_key",
            name=op.f("uq_outbox_events_tenant_id_kind_dedupe_key"),
        ),
    )
    op.create_index(
        "ix_outbox_events_unfinished",
        "outbox_events",
        ["available_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )
    op.create_table(
        "user_sessions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ip_prefix", sa.Text(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_sessions_user_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_user_sessions_token_hash")),
    )
    op.create_index(op.f("ix_user_sessions_user_id"), "user_sessions", ["user_id"], unique=False)

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON user_sessions, email_tokens TO vea_app")

    protect_tenant_table("outbox_events", grants="SELECT, INSERT")
    # Account email has no tenant. The application may add these rows but never read them.
    op.execute(
        "CREATE POLICY account_email ON outbox_events FOR INSERT TO vea_app "
        f"WITH CHECK (tenant_id IS NULL AND {TENANT} IS NULL AND kind = 'account_email')"
    )
    # The functions below run as the owner, which is also bound by row-level security.
    op.execute("CREATE POLICY worker ON outbox_events TO vea_owner USING (true) WITH CHECK (true)")
    op.execute(CLAIM)
    op.execute(FINISH)
    for function in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO vea_app")


def downgrade() -> None:
    for function in FUNCTIONS:
        op.execute(f"DROP FUNCTION {function}")
    op.drop_table("user_sessions")
    op.drop_table("outbox_events")
    op.drop_table("email_tokens")
