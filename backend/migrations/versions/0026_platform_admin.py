"""The site operator's admin page: a short unlock, an access log, and two owner functions

Revision ID: 0026
Revises: 0025
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

# Each function works only for an unlocked session, and writes the log itself, so neither can be
# used without leaving a trace.
UNLOCKED = """
  SELECT s.user_id INTO operator FROM public.user_sessions s
  WHERE s.id = p_session AND s.admin_until > now()
    AND s.revoked_at IS NULL AND s.expires_at > now();
  IF operator IS NULL THEN
    RAISE EXCEPTION 'the admin page is locked' USING ERRCODE = 'insufficient_privilege';
  END IF;
"""

# Totals only: no customer, call, message or email leaves it. Usage follows
# app/services/plans.py: from the plan's start, month by month, or the calendar month (UTC).
LIST = f"""
CREATE FUNCTION platform_businesses(p_session uuid)
RETURNS TABLE (
  id uuid, name text, status text, is_demo boolean, created_at timestamptz, plan_key text,
  period_starts_at timestamptz, call_minutes integer, chats integer, month_cost_micros bigint
)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
#variable_conflict use_column
DECLARE
  operator uuid;
  utc timestamp := now() AT TIME ZONE 'UTC';
BEGIN
  {UNLOCKED}
  INSERT INTO public.platform_access_log (user_id, action) VALUES (operator, 'list');
  RETURN QUERY
  SELECT t.id, t.name, t.status, t.is_demo, t.created_at, s.plan_key,
    p.starts AT TIME ZONE 'UTC',
    (SELECT ceil(coalesce(sum(c.duration_seconds), 0) / 60.0)::integer FROM public.calls c
      WHERE c.tenant_id = t.id AND c.created_at >= p.starts AT TIME ZONE 'UTC'),
    (SELECT count(*)::integer FROM public.messages m
      JOIN public.conversations v ON v.tenant_id = m.tenant_id AND v.id = m.conversation_id
      WHERE m.tenant_id = t.id AND v.channel = 'dashboard' AND m.role = 'user'
        AND m.content->0->>'type' = 'text' AND m.created_at >= p.starts AT TIME ZONE 'UTC'),
    (SELECT coalesce(sum(d.cost_micros), 0)::bigint FROM public.tenant_spend d
      WHERE d.tenant_id = t.id AND d.day >= date_trunc('month', utc)::date)
  FROM public.tenants t
  LEFT JOIN public.subscriptions s ON s.tenant_id = t.id
  CROSS JOIN LATERAL (
    SELECT coalesce(s.started_at AT TIME ZONE 'UTC', date_trunc('month', utc)) AS anchor
  ) a
  CROSS JOIN LATERAL (
    SELECT ((extract(year FROM utc) - extract(year FROM a.anchor)) * 12
      + extract(month FROM utc) - extract(month FROM a.anchor))::integer AS n
  ) months
  CROSS JOIN LATERAL (
    SELECT CASE WHEN a.anchor + make_interval(months => n) > utc
      THEN a.anchor + make_interval(months => n - 1)
      ELSE a.anchor + make_interval(months => n) END AS starts
  ) p
  ORDER BY t.created_at DESC;
END
$$
"""

CHANGE_PLAN = f"""
CREATE FUNCTION platform_change_plan(
  p_session uuid, p_key text, p_price_cents integer, p_call_minutes integer, p_chats integer,
  p_extra_minute_cents integer, p_daily_ai_limit_micros bigint, p_reason text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
  operator uuid;
  before public.plans;
  after public.plans;
BEGIN
  {UNLOCKED}
  SELECT * INTO before FROM public.plans WHERE key = p_key FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  UPDATE public.plans SET price_cents = p_price_cents, call_minutes = p_call_minutes,
    chats = p_chats, extra_minute_cents = p_extra_minute_cents,
    daily_ai_limit_micros = p_daily_ai_limit_micros, updated_at = now()
  WHERE key = p_key RETURNING * INTO after;
  INSERT INTO public.platform_access_log (user_id, action, reason, changes)
  VALUES (operator, 'change_plan', p_reason, jsonb_build_object('plan', p_key,
    'from', to_jsonb(before) - ARRAY['id', 'key', 'created_at', 'updated_at', 'position', 'name'],
    'to', to_jsonb(after) - ARRAY['id', 'key', 'created_at', 'updated_at', 'position', 'name']));
  RETURN true;
END
$$
"""
FUNCTIONS = (
    "platform_businesses(uuid)",
    "platform_change_plan(uuid, text, integer, integer, integer, integer, bigint, text)",
)
SWEPT = ("tenants", "subscriptions", "tenant_spend")


def upgrade() -> None:
    op.add_column(
        "user_sessions", sa.Column("admin_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_table(
        "platform_access_log",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("business_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("changes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action IN ('unlock', 'list', 'view', 'set_plan', 'change_plan')",
            name=op.f("ck_platform_access_log_action"),
        ),
        sa.CheckConstraint(
            "action IN ('unlock', 'list') OR reason IS NOT NULL",
            name=op.f("ck_platform_access_log_reason"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_platform_access_log_user_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_platform_access_log")),
    )
    op.create_index("ix_platform_access_log_created_at", "platform_access_log", ["created_at"])
    op.execute("GRANT SELECT, INSERT ON platform_access_log TO vea_app")
    # Row security also binds the owner, which the functions run as. Reading only.
    for table in SWEPT:
        op.execute(f"CREATE POLICY platform_admin ON {table} FOR SELECT TO vea_owner USING (true)")
    op.execute(LIST)
    op.execute(CHANGE_PLAN)
    for function in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO vea_app")


def downgrade() -> None:
    for function in FUNCTIONS:
        op.execute(f"DROP FUNCTION {function}")
    for table in SWEPT:
        op.execute(f"DROP POLICY platform_admin ON {table}")
    op.drop_table("platform_access_log")
    op.drop_column("user_sessions", "admin_until")
