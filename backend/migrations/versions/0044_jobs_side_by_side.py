"""Jobs done side by side, and records of finished ones not kept for good

Revision ID: 0044
Revises: 0043
"""

from importlib import import_module

from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

# A business's calendars, and its QuickBooks company, take one job at a time. Handed out together,
# all but one would find it busy, and could use up their tries. Waiting costs them none.
TAKE_TURNS = """
      AND NOT (o.kind IN ('calendar_sync', 'quickbooks_invoice') AND EXISTS (
        SELECT 1 FROM public.outbox_events x
        WHERE x.status IN ('pending', 'processing')
          AND x.tenant_id = o.tenant_id AND x.kind = o.kind AND x.id <> o.id
          AND ((x.status = 'processing' AND x.locked_until >= now())
            OR (((x.status = 'pending' AND x.available_at <= now())
                OR (x.status = 'processing' AND x.locked_until < now()))
              AND (x.available_at, x.id) < (o.available_at, o.id)))))"""
ORDER = "\n    ORDER BY o.available_at\n"

# Across businesses, so it runs as the owner. It returns only a count. `available_at` is close to
# when the job finished. Failed jobs stay, without what they held, as the record of what went wrong.
# At most `most` of each at a time, so that a long backlog never holds the tables for long.
FORGET = """
CREATE FUNCTION forget_finished_work(before timestamptz, most integer) RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  WITH jobs AS (
    DELETE FROM public.outbox_events WHERE id IN (
      SELECT id FROM public.outbox_events
      WHERE status = 'done' AND available_at < before
      LIMIT most FOR UPDATE SKIP LOCKED
    ) RETURNING 1
  ), requests AS (
    DELETE FROM public.webhook_events WHERE id IN (
      SELECT id FROM public.webhook_events WHERE created_at < before LIMIT most
    ) RETURNING 1
  )
  SELECT ((SELECT count(*) FROM jobs) + (SELECT count(*) FROM requests))::integer
$$
"""


def claim() -> str:
    """How jobs were handed out until now."""
    changes = import_module("migrations.versions.0041_leaving").functions()
    (found,) = [new for _, new in changes if "FUNCTION claim_outbox_events" in new]
    return str(found)


def put(definition: str) -> None:
    op.execute(definition.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))


def upgrade() -> None:
    before = claim()
    assert before.count(ORDER) == 1  # noqa: S101 - or the change would silently do nothing
    put(before.replace(ORDER, TAKE_TURNS + ORDER))
    op.execute(FORGET)
    op.execute("REVOKE ALL ON FUNCTION forget_finished_work(timestamptz, integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION forget_finished_work(timestamptz, integer) TO vea_app")


def downgrade() -> None:
    put(claim())
    op.execute("DROP FUNCTION forget_finished_work(timestamptz, integer)")
