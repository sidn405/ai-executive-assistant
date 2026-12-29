"""Suspending a business, deleting one with 30 days to undo it, and deleting an account

Revision ID: 0041
Revises: 0040
"""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
OLD_ACTIONS = "'unlock', 'list', 'view', 'set_plan', 'change_plan', 'resume_newsletters'"
# What still has to happen for a closed business: following its payments, telling its owners,
# refusing a call to a customer, and erasing it. Everything else waits until it is open again.
STILL = (
    "'billing_check', 'billing_sync', 'billing_email', 'extra_minutes', 'payment_sync', "
    "'outbound_call', 'business_notice', 'erase_business'"
)


def closed(tenant: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM public.tenants held WHERE held.id = {tenant} "
        "AND held.status IN ('suspended', 'deleting'))"
    )


def held(event: str) -> str:
    return f"({event}.kind NOT IN ({STILL}) AND {closed(f'{event}.tenant_id')})"


def earlier(name: str, variable: str) -> str:
    definition: str = getattr(import_module(f"migrations.versions.{name}"), variable)
    return definition


def put(definition: str) -> None:
    op.execute(definition.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))


def with_change(definition: str, old: str, new: str) -> str:
    if definition.count(old) != 1:
        raise ValueError(f"expected once: {old}")
    return definition.replace(old, new)


def functions() -> list[tuple[str, str]]:
    """Each function that looks across businesses, as it was and as it is now."""
    changes = (
        (
            "0016_knowledge_documents",
            "QUEUE_MISSING",
            "    WHERE c.embedding_model IS DISTINCT FROM model\n",
            f"      AND NOT {closed('c.tenant_id')}\n",
        ),
        (
            "0022_morning_briefing",
            "QUEUE",
            "    WHERE p.briefing_at IS NOT NULL\n",
            f"      AND NOT {closed('p.tenant_id')}\n",
        ),
        (
            "0030_automations",
            "QUEUE",
            "    WHERE a.next_run_at <= at\n",
            f"      AND NOT {closed('a.tenant_id')}\n",
        ),
        (
            "0034_supplies",
            "QUEUE",
            "      WHERE s.next_on <= (at AT TIME ZONE 'UTC')::date + 1\n",
            f"        AND NOT {closed('s.tenant_id')}\n",
        ),
    )
    found = []
    for name, variable, after, extra in changes:
        old = earlier(name, variable)
        found.append((old, with_change(old, after, after + extra)))
    claim = earlier("0002_sessions_and_outbox", "CLAIM")
    dues = (
        "    WHERE (o.status = 'pending' AND o.available_at <= now())\n"
        "       OR (o.status = 'processing' AND o.locked_until < now() "
        "AND o.attempts < max_attempts)\n"
    )
    open_dues = dues.replace("WHERE (", "WHERE ((").rstrip("\n")
    open_dues += f")\n      AND NOT {held('o')}\n"
    found.append((claim, with_change(claim, dues, open_dues)))
    overdue = earlier("0039_overdue_jobs", "OVERDUE")
    late = (
        "  SELECT count(*) FROM public.outbox_events\n"
        "  WHERE (status = 'pending' AND available_at < now() - late)\n"
        "     OR (status = 'processing' AND locked_until < now() - late);\n"
    )
    found.append(
        (
            overdue,
            with_change(
                overdue,
                late,
                "  SELECT count(*) FROM public.outbox_events e\n"
                "  WHERE ((e.status = 'pending' AND e.available_at < now() - late)\n"
                "     OR (e.status = 'processing' AND e.locked_until < now() - late))\n"
                f"    AND NOT {held('e')};\n",
            ),
        )
    )
    return found


# The one that is due and not yet queued. A try that failed for good is queued again by the next
# hourly sweep, so a business is never left half gone.
QUEUE = """
CREATE FUNCTION queue_erasures() RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  WITH queued AS (
    INSERT INTO public.outbox_events (tenant_id, kind, payload, dedupe_key)
    SELECT t.id, 'erase_business', '{}'::jsonb, 'erase' FROM public.tenants t
    WHERE t.status = 'deleting' AND t.erase_after <= now()
    ON CONFLICT (tenant_id, kind, dedupe_key) DO UPDATE
      SET status = 'pending', attempts = 0, available_at = now(), locked_until = NULL,
          last_error = NULL
      WHERE public.outbox_events.status IN ('done', 'failed')
    RETURNING 1
  )
  SELECT count(*)::integer FROM queued
$$
"""

# Erases every row of one business whose 30 days are over, and nothing at any other time. The
# tables come from the catalog, so one added later is included. All of it is one statement: keys
# between the tables are checked at its end, when none of the rows are left. Row security binds the
# function too, so even a mistake in it could not reach another business.
ERASE = """
CREATE FUNCTION erase_business(business uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
  before text := current_setting('app.tenant_id', true);
  parts text;
BEGIN
  PERFORM set_config('app.tenant_id', business::text, true);
  PERFORM 1 FROM public.tenants t
    WHERE t.id = business AND t.status = 'deleting' AND t.erase_after <= now() FOR UPDATE;
  IF NOT FOUND THEN
    PERFORM set_config('app.tenant_id', coalesce(before, ''), true);
    RETURN false;
  END IF;
  SELECT string_agg(
    format('%I AS (DELETE FROM public.%I WHERE tenant_id = $1)', 'x_' || c.relname, c.relname), ', ')
  INTO parts
  FROM pg_catalog.pg_class c
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
  JOIN pg_catalog.pg_attribute a
    ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
  WHERE c.relkind = 'r';
  EXECUTE 'WITH ' || parts || ' DELETE FROM public.tenants WHERE id = $1' USING business;
  PERFORM set_config('app.tenant_id', coalesce(before, ''), true);
  RETURN true;
END
$$
"""


def allow(table: str, name: str, rule: str) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table)
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, rule)


def upgrade() -> None:
    op.add_column("tenants", sa.Column("suspended_at", TIME, nullable=True))
    op.add_column("tenants", sa.Column("erase_after", TIME, nullable=True))
    op.add_column(
        "tenants",
        sa.Column("renewal_stopped", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    # Neither status could be set from the app before now. Row security would hide the rows.
    op.execute("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE tenants SET suspended_at = now() WHERE status = 'suspended'")
    op.execute(
        "UPDATE tenants SET erase_after = now() + interval '30 days' WHERE status = 'deleting'"
    )
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    op.create_check_constraint(
        op.f("ck_tenants_erase_after"),
        "tenants",
        "(status = 'deleting') = (erase_after IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_tenants_suspended_at"),
        "tenants",
        "status = 'deleting' OR (status = 'suspended') = (suspended_at IS NOT NULL)",
    )
    allow("users", "status", "status IN ('active', 'disabled', 'deleted')")
    allow("platform_access_log", "action", f"action IN ({OLD_ACTIONS}, 'suspend', 'reinstate')")
    for _, new in functions():
        put(new)
    calendars = import_module("migrations.versions.0020_several_calendar_accounts")
    calendars._functions(f"{calendars.NEW_READY} AND NOT {closed('c.tenant_id')}")
    for definition, signature in (
        (QUEUE, "queue_erasures()"),
        (ERASE, "erase_business(uuid)"),
    ):
        op.execute(definition)
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION erase_business(uuid)")
    op.execute("DROP FUNCTION queue_erasures()")
    calendars = import_module("migrations.versions.0020_several_calendar_accounts")
    calendars._functions(calendars.NEW_READY)
    for old, _ in functions():
        put(old)
    op.execute(
        "UPDATE platform_access_log SET action = 'view' WHERE action IN ('suspend', 'reinstate')"
    )
    allow("platform_access_log", "action", f"action IN ({OLD_ACTIONS})")
    op.execute("UPDATE users SET status = 'disabled' WHERE status = 'deleted'")
    allow("users", "status", "status IN ('active', 'disabled')")
    op.drop_constraint(op.f("ck_tenants_suspended_at"), "tenants")
    op.drop_constraint(op.f("ck_tenants_erase_after"), "tenants")
    for column in ("renewal_stopped", "erase_after", "suspended_at"):
        op.drop_column("tenants", column)
