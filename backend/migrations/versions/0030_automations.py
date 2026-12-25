"""Automations and their runs, and which plans include them

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
TRIGGERS = (
    "'customer_added', 'lead_added', 'lead_won', 'appointment_finished', 'quote_unanswered', "
    "'quote_accepted', 'invoice_unpaid', 'invoice_paid', 'caller_message', 'task_added', "
    "'task_done', 'schedule'"
)
OLD_CATEGORIES = (
    "'owner', 'assistant', 'appointment_confirmed', 'appointment_changed', "
    "'appointment_reminder', 'payment_link'"
)
# (table, constraint, what it allowed before, what it allows now, what an automation's rows become
# if this is undone)
WIDER = (
    ("email_messages", "category", OLD_CATEGORIES, f"{OLD_CATEGORIES}, 'automation'", "owner"),
    ("tasks", "source", "'call', 'manual'", "'call', 'manual', 'automation'", "manual"),
    (
        "billing_documents",
        "source",
        "'manual', 'assistant'",
        "'manual', 'assistant', 'automation'",
        "manual",
    ),
)

# Queues each scheduled automation whose time has come. The key holds that time, so a time is
# queued once; the job then sets the next one. It returns a count and writes only ids and the time,
# so it can look across businesses safely.
QUEUE = """
CREATE FUNCTION queue_automations(at timestamptz) RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  WITH queued AS (
    INSERT INTO public.outbox_events (tenant_id, kind, payload, dedupe_key)
    SELECT a.tenant_id, 'automation_due',
      jsonb_build_object('automation_id', a.id, 'at', a.next_run_at),
      a.id::text || ':' || extract(epoch FROM a.next_run_at)::bigint::text
    FROM public.automations a
    WHERE a.next_run_at <= at
    ON CONFLICT (tenant_id, kind, dedupe_key) DO NOTHING
    RETURNING 1
  )
  SELECT count(*)::integer FROM queued
$$
"""


def common() -> list[sa.Column[object]]:
    return [
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", TIME, server_default=sa.text("now()"), nullable=False),
    ]


def allow(table: str, column: str, values: str) -> None:
    name = op.f(f"ck_{table}_{column}")
    op.drop_constraint(name, table)
    op.create_check_constraint(name, table, f"{column} IN ({values})")


def upgrade() -> None:
    op.add_column(
        "plans", sa.Column("automations", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.execute("UPDATE plans SET automations = true WHERE key IN ('executive', 'premier')")
    op.create_table(
        "automations",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("wait_hours", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("every", sa.Text(), nullable=True),
        sa.Column("weekday", sa.SmallInteger(), nullable=True),
        sa.Column("month_day", sa.SmallInteger(), nullable=True),
        sa.Column("at_time", sa.Time(), nullable=True),
        sa.Column("next_run_at", TIME, nullable=True),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("settings", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", TIME, server_default=sa.text("now()"), nullable=False),
        *common(),
        sa.CheckConstraint(
            "char_length(name) BETWEEN 1 AND 200", name=op.f("ck_automations_name_length")
        ),
        sa.CheckConstraint(f"trigger IN ({TRIGGERS})", name=op.f("ck_automations_trigger")),
        sa.CheckConstraint(
            "action IN ('add_task', 'email_customer', 'prepare_document')",
            name=op.f("ck_automations_action"),
        ),
        sa.CheckConstraint("wait_hours BETWEEN 0 AND 2160", name=op.f("ck_automations_wait_hours")),
        sa.CheckConstraint("every IN ('day', 'week', 'month')", name=op.f("ck_automations_every")),
        sa.CheckConstraint(
            "(trigger = 'schedule') = (every IS NOT NULL) "
            "AND (every IS NULL) = (at_time IS NULL) "
            "AND (every IS NOT DISTINCT FROM 'week') = (weekday IS NOT NULL) "
            "AND (every IS NOT DISTINCT FROM 'month') = (month_day IS NOT NULL)",
            name=op.f("ck_automations_schedule"),
        ),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name=op.f("ck_automations_weekday")),
        sa.CheckConstraint("month_day BETWEEN 1 AND 31", name=op.f("ck_automations_month_day")),
        # One that is off, or not on a schedule, never has a next time.
        sa.CheckConstraint(
            "(enabled AND trigger = 'schedule') = (next_run_at IS NOT NULL)",
            name=op.f("ck_automations_next_run_at"),
        ),
        sa.CheckConstraint(
            "customer_id IS NULL OR trigger = 'schedule'", name=op.f("ck_automations_customer")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_automations_tenant_id")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_automations_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_automations_created_by")
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_automations_updated_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_automations")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_automations_tenant_id_id")),
    )
    op.create_index("ix_automations_tenant_id_trigger", "automations", ["tenant_id", "trigger"])
    op.create_index(
        "ix_automations_next_run_at",
        "automations",
        ["next_run_at"],
        postgresql_where=sa.text("next_run_at IS NOT NULL"),
    )
    protect_tenant_table("automations")
    op.create_table(
        "automation_runs",
        sa.Column("automation_id", sa.Uuid(), nullable=False),
        sa.Column("event_key", sa.Text(), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=True),
        sa.Column("depth", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.Text(), server_default="waiting", nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("due_at", TIME, nullable=False),
        sa.Column("finished_at", TIME, nullable=True),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("made_id", sa.Uuid(), nullable=True),
        *common(),
        sa.CheckConstraint(
            "status IN ('waiting', 'done', 'skipped', 'failed', 'stopped')",
            name=op.f("ck_automation_runs_status"),
        ),
        sa.CheckConstraint(
            "(status = 'waiting') = (finished_at IS NULL)",
            name=op.f("ck_automation_runs_finished_at"),
        ),
        sa.CheckConstraint(
            "(status = 'done') = (made_id IS NOT NULL)", name=op.f("ck_automation_runs_made_id")
        ),
        # The limit on one automation setting off another, kept here as well as in the code.
        sa.CheckConstraint(
            "depth BETWEEN 1 AND 3 OR (depth = 4 AND status = 'stopped')",
            name=op.f("ck_automation_runs_depth"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_automation_runs_tenant_id")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "automation_id"],
            ["automations.tenant_id", "automations.id"],
            name=op.f("fk_automation_runs_tenant_id_automation_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_automation_runs_tenant_id_customer_id"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_automation_runs")),
        sa.UniqueConstraint(
            "tenant_id",
            "automation_id",
            "event_key",
            name=op.f("uq_automation_runs_tenant_id_automation_id_event_key"),
        ),
    )
    op.create_index(
        "ix_automation_runs_tenant_id_created_at", "automation_runs", ["tenant_id", "created_at"]
    )
    protect_tenant_table("automation_runs")
    for table, column, _, now, _ in WIDER:
        allow(table, column, now)
    # The function runs as the owner, which row security also binds: let it read which automations
    # are due. It can't change them.
    op.execute("CREATE POLICY automation_sweep ON automations FOR SELECT TO vea_owner USING (true)")
    op.execute(QUEUE)
    op.execute("REVOKE ALL ON FUNCTION queue_automations(timestamptz) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION queue_automations(timestamptz) TO vea_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION queue_automations(timestamptz)")
    op.execute("DELETE FROM outbox_events WHERE kind IN ('automation_due', 'automation_run')")
    # What automations made stays, as if made by hand.
    for table, column, before, _, becomes in WIDER:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"UPDATE {table} SET {column} = '{becomes}' WHERE {column} = 'automation'")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        allow(table, column, before)
    op.drop_table("automation_runs")
    op.drop_table("automations")
    op.drop_column("plans", "automations")
