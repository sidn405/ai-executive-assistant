"""Calls to customers: who agreed, when they may be made, and each one

Revision ID: 0036
Revises: 0035
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)
E164 = r"^\+[1-9][0-9]{6,14}$"
KEEP = "SELECT, INSERT, UPDATE"  # never deleted: these are the record of what was allowed


def table(name: str, *parts: sa.Column[object] | sa.Constraint) -> None:
    op.create_table(
        name,
        *[p for p in parts if isinstance(p, sa.Column)],
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("created_at", TIME, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", TIME, server_default=sa.text("now()"), nullable=False),
        *[p for p in parts if not isinstance(p, sa.Column)],
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name=op.f(f"fk_{name}_tenant_id")),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
    )
    protect_tenant_table(name, grants=KEEP)


def text(name: str, *, needed: bool = False, default: str | None = None) -> sa.Column[object]:
    return sa.Column(name, sa.Text(), nullable=not needed, server_default=default)


def at(name: str) -> sa.Column[object]:
    return sa.Column(name, TIME, nullable=True)


def user(name: str, table: str) -> tuple[sa.Column[object], sa.Constraint]:
    return (
        sa.Column(name, sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint([name], ["users.id"], name=op.f(f"fk_{table}_{name}")),
    )


def link(
    name: str, table: str, parent: str, *, needed: bool = False
) -> tuple[sa.Column[object], sa.Constraint]:
    return (
        sa.Column(name, sa.Uuid(), nullable=not needed),
        sa.ForeignKeyConstraint(
            ["tenant_id", name],
            [f"{parent}.tenant_id", f"{parent}.id"],
            name=op.f(f"fk_{table}_tenant_id_{name}"),
        ),
    )


def check(table: str, name: str, rule: str) -> sa.Constraint:
    return sa.CheckConstraint(sa.text(rule), name=op.f(f"ck_{table}_{name}"))


def unique(table: str, *columns: str) -> sa.Constraint:
    return sa.UniqueConstraint(*columns, name=op.f(f"uq_{table}_{'_'.join(columns)}"))


def direction(allowed: str) -> None:
    op.drop_constraint(op.f("ck_calls_direction"), "calls", type_="check")
    op.create_check_constraint(op.f("ck_calls_direction"), "calls", f"direction IN ({allowed})")


def upgrade() -> None:
    op.add_column(
        "plans",
        sa.Column("outbound_calls", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute("UPDATE plans SET outbound_calls = true WHERE key = 'premier'")
    direction("'inbound', 'outbound'")
    name = "call_consents"
    table(
        name,
        text("number", needed=True),
        text("status", needed=True),
        text("how"),
        text("timezone"),
        at("agreed_at"),
        *user("recorded_by", name),
        at("ended_at"),
        text("ended_by"),
        check(name, "number", f"number ~ '{E164}'"),
        check(name, "status", "status IN ('agreed', 'ended')"),
        check(name, "ended_by", "ended_by IN ('customer', 'business')"),
        check(
            name,
            "agreed",
            "status <> 'agreed' OR "
            "(how IS NOT NULL AND agreed_at IS NOT NULL AND timezone IS NOT NULL)",
        ),
        check(
            name,
            "ended",
            "(status = 'ended') = (ended_at IS NOT NULL) "
            "AND (ended_at IS NULL) = (ended_by IS NULL)",
        ),
        check(name, "how_length", "char_length(how) BETWEEN 1 AND 200"),
        unique(name, "tenant_id", "number"),
    )
    name = "outbound_rules"
    table(
        name,
        sa.Column("starts_at", sa.Time(), server_default="09:00", nullable=False),
        sa.Column("ends_at", sa.Time(), server_default="18:00", nullable=False),
        sa.Column("weekends", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("daily_most", sa.SmallInteger(), server_default=sa.text("10"), nullable=False),
        check(name, "hours", "starts_at >= '08:00' AND ends_at <= '20:00' AND starts_at < ends_at"),
        check(name, "daily_most", "daily_most BETWEEN 1 AND 50"),
        unique(name, "tenant_id"),
    )
    name = "outbound_calls"
    table(
        name,
        *link("customer_id", name, "customers", needed=True),
        text("number", needed=True),
        text("purpose", needed=True),
        text("objective"),
        at("objective_checked_at"),
        *link("appointment_id", name, "appointments"),
        *link("document_id", name, "billing_documents"),
        text("status", needed=True, default="waiting"),
        text("reason"),
        *user("created_by", name),
        *user("approved_by", name),
        at("approved_at"),
        at("due_at"),
        at("dialled_at"),
        text("provider_call_id"),
        *link("call_id", name, "calls"),
        check(name, "number", f"number ~ '{E164}'"),
        check(name, "purpose", "purpose IN ('appointment', 'invoice', 'information', 'other')"),
        check(
            name,
            "status",
            "status IN ('waiting', 'approved', 'dialling', 'answered', 'done', 'missed', "
            "'failed', 'stopped', 'cancelled')",
        ),
        check(name, "invoice", "(purpose = 'invoice') = (document_id IS NOT NULL)"),
        check(name, "appointment", "appointment_id IS NULL OR purpose = 'appointment'"),
        check(
            name,
            "has_a_reason",
            "objective IS NOT NULL OR document_id IS NOT NULL OR appointment_id IS NOT NULL",
        ),
        check(name, "objective_length", "char_length(objective) BETWEEN 1 AND 500"),
        check(name, "objective_checked", "objective IS NULL OR objective_checked_at IS NOT NULL"),
        check(
            name,
            "approved",
            "status IN ('waiting', 'cancelled') OR "
            "(approved_by IS NOT NULL AND approved_at IS NOT NULL AND due_at IS NOT NULL)",
        ),
        check(
            name,
            "dialled",
            "status NOT IN ('dialling', 'answered', 'done', 'missed', 'failed') "
            "OR dialled_at IS NOT NULL",
        ),
        unique(name, "tenant_id", "id"),
        unique(name, "tenant_id", "call_id"),
    )
    op.create_index("ix_outbound_calls_tenant_id_created_at", name, ["tenant_id", "created_at"])
    op.create_index("ix_outbound_calls_tenant_id_dialled_at", name, ["tenant_id", "dialled_at"])
    op.create_index(
        "uq_outbound_calls_open_number",
        name,
        ["tenant_id", "number"],
        unique=True,
        postgresql_where=sa.text("status IN ('waiting', 'approved')"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM outbox_events WHERE kind = 'outbound_call'")
    for name in ("outbound_calls", "outbound_rules", "call_consents"):
        op.drop_table(name)
    # The calls themselves stay in the history, which before this had only one direction.
    op.execute("ALTER TABLE calls NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE calls SET direction = 'inbound' WHERE direction = 'outbound'")
    op.execute("ALTER TABLE calls FORCE ROW LEVEL SECURITY")
    direction("'inbound'")
    op.drop_column("plans", "outbound_calls")
