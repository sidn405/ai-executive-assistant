"""Several calendar accounts a business: one for appointments, all for busy times

Revision ID: 0020
Revises: 0019
"""

from alembic import op

from migrations.tenancy import TENANT

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

OLD_READY = "c.write_calendar_id IS NOT NULL"
# An account syncs if appointments go to it, its events block times, or it still holds events
# written while appointments went to it (removed by its next sync, so another account can take
# them over).
NEW_READY = """(c.write_calendar_id IS NOT NULL OR cardinality(c.busy_calendar_ids) > 0
         OR EXISTS (SELECT 1 FROM public.calendar_event_links l
                    WHERE l.tenant_id = c.tenant_id AND l.connection_id = c.id))"""


# The same functions as in 0017, with which accounts are ready to sync as a parameter.
def _queue(where: str, ready: str, name: str, returns: str) -> str:
    body = f"""
  INSERT INTO public.outbox_events (tenant_id, kind, payload, dedupe_key)
  SELECT c.tenant_id, 'calendar_sync', jsonb_build_object('connection_id', c.id), c.id::text
  FROM public.calendar_connections c
  WHERE {where} {ready} AND c.problem IS DISTINCT FROM 'signed_out'
  ON CONFLICT (tenant_id, kind, dedupe_key) DO UPDATE
    SET status = 'pending', attempts = 0, available_at = now(), locked_until = NULL,
        last_error = NULL, payload = EXCLUDED.payload
    WHERE public.outbox_events.status IN ('done', 'failed')
  RETURNING 1
"""
    again = f"""
  INSERT INTO public.outbox_events (tenant_id, kind, payload, dedupe_key, available_at)
  SELECT c.tenant_id, 'calendar_sync', jsonb_build_object('connection_id', c.id),
         c.id::text || '/again', now() + interval '30 seconds'
  FROM public.calendar_connections c
  JOIN public.outbox_events e
    ON e.tenant_id = c.tenant_id AND e.kind = 'calendar_sync' AND e.dedupe_key = c.id::text
   AND e.status = 'processing'
  WHERE {where} {ready} AND c.problem IS DISTINCT FROM 'signed_out'
  ON CONFLICT (tenant_id, kind, dedupe_key) DO UPDATE
    SET status = 'pending', attempts = 0, available_at = EXCLUDED.available_at,
        locked_until = NULL, last_error = NULL
    WHERE public.outbox_events.status IN ('done', 'failed')
"""
    return f"""
CREATE OR REPLACE FUNCTION {name}() RETURNS {returns}
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  {again};
  WITH queued AS ({body})
  SELECT {"count(*)::integer" if returns == "integer" else "NULL"} FROM queued
$$
"""


def _functions(ready: str) -> None:
    op.execute(_queue(f"c.tenant_id = {TENANT} AND", ready, "request_calendar_sync", "void"))
    op.execute(_queue("", ready, "queue_calendar_syncs", "integer"))


def upgrade() -> None:
    op.drop_constraint("uq_calendar_connections_tenant_id", "calendar_connections", type_="unique")
    op.create_index(
        "uq_calendar_connections_bookings",
        "calendar_connections",
        ["tenant_id"],
        unique=True,
        postgresql_where="write_calendar_id IS NOT NULL",
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_calendar_connections_account "
        "ON calendar_connections (tenant_id, provider, lower(account_name))"
    )
    # The functions run as the owner, which row security also binds: let them see which
    # accounts still hold written events. Ids only; they can't change them.
    op.execute(
        "CREATE POLICY calendar_sweep ON calendar_event_links FOR SELECT TO vea_owner USING (true)"
    )
    _functions(NEW_READY)


def downgrade() -> None:
    _functions(OLD_READY)
    op.execute("DROP POLICY calendar_sweep ON calendar_event_links")
    # One account a business again: keep the one appointments go to, else the oldest. The
    # others are forgotten, with their busy times and links; events written stay in them.
    op.execute("ALTER TABLE calendar_connections NO FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        DELETE FROM calendar_connections c
        WHERE c.id <> (
          SELECT k.id FROM calendar_connections k WHERE k.tenant_id = c.tenant_id
          ORDER BY k.write_calendar_id IS NULL, k.created_at, k.id LIMIT 1
        )
        """
    )
    op.execute("ALTER TABLE calendar_connections FORCE ROW LEVEL SECURITY")
    op.execute("DROP INDEX uq_calendar_connections_account")
    op.drop_index("uq_calendar_connections_bookings", table_name="calendar_connections")
    op.create_unique_constraint(
        "uq_calendar_connections_tenant_id", "calendar_connections", ["tenant_id"]
    )
