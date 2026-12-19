"""A morning briefing email at a time the business chooses

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

# Queues today's briefing for each business whose chosen time has come, once a day: the day is
# the key. Three hours late is too late, so choosing 7:00 in the afternoon sends nothing until
# tomorrow. The time zone's name is taken from PostgreSQL's own list, so one it doesn't know
# leaves out that business instead of failing the sweep for all of them. It returns a count and
# writes only a date, so it can look across businesses safely.
QUEUE = """
CREATE FUNCTION queue_briefings(at timestamptz) RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  WITH due AS (
    SELECT p.tenant_id, p.briefing_at, at AT TIME ZONE z.name AS local
    FROM public.business_profiles p
    JOIN pg_catalog.pg_timezone_names z ON z.name = p.timezone
    WHERE p.briefing_at IS NOT NULL
  ), queued AS (
    INSERT INTO public.outbox_events (tenant_id, kind, payload, dedupe_key)
    SELECT tenant_id, 'briefing', jsonb_build_object('day', local::date), local::date::text
    FROM due
    WHERE local >= local::date + briefing_at
      AND local < local::date + briefing_at + interval '3 hours'
    ON CONFLICT (tenant_id, kind, dedupe_key) DO NOTHING
    RETURNING 1
  )
  SELECT count(*)::integer FROM queued
$$
"""


def upgrade() -> None:
    op.add_column("business_profiles", sa.Column("briefing_at", sa.Time(), nullable=True))
    op.create_check_constraint(
        op.f("ck_business_profiles_briefing_at"),
        "business_profiles",
        "briefing_at BETWEEN '04:00' AND '12:00'",
    )
    # The function runs as the owner, which row security also binds: let it read which
    # businesses want a briefing. It can't change them.
    op.execute(
        "CREATE POLICY briefing_sweep ON business_profiles FOR SELECT TO vea_owner USING (true)"
    )
    op.execute(QUEUE)
    op.execute("REVOKE ALL ON FUNCTION queue_briefings(timestamptz) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION queue_briefings(timestamptz) TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION queue_briefings(timestamptz)")
    op.execute("DROP POLICY briefing_sweep ON business_profiles")
    op.execute("DELETE FROM outbox_events WHERE kind IN ('briefing', 'briefing_email')")
    op.drop_constraint(op.f("ck_business_profiles_briefing_at"), "business_profiles", type_="check")
    op.drop_column("business_profiles", "briefing_at")
