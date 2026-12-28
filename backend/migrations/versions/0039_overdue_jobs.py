"""The health check can tell when background jobs are not being done

Revision ID: 0039
Revises: 0038
"""

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None

# A count and nothing else: the app may not read jobs that belong to other businesses.
OVERDUE = """
CREATE FUNCTION overdue_outbox_events(late interval) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT count(*) FROM public.outbox_events
  WHERE (status = 'pending' AND available_at < now() - late)
     OR (status = 'processing' AND locked_until < now() - late);
$$
"""


def upgrade() -> None:
    op.execute(OVERDUE)
    op.execute("REVOKE ALL ON FUNCTION overdue_outbox_events(interval) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION overdue_outbox_events(interval) TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION overdue_outbox_events(interval)")
