"""A calendar sync asked for while one is running keeps saying which calendar it is for

Finished jobs lose what they held, and this one was used again without putting it back, so from the
second time on it failed. The five-minute sync hid that.

Revision ID: 0046
Revises: 0045
"""

from importlib import import_module

from alembic import op

from migrations.tenancy import TENANT

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None

BEFORE = "available_at = EXCLUDED.available_at,\n"
AFTER = "available_at = EXCLUDED.available_at,\n        payload = EXCLUDED.payload,\n"


def definitions() -> list[str]:
    """The two functions as 0041 left them."""
    calendars = import_module("migrations.versions.0020_several_calendar_accounts")
    closed = import_module("migrations.versions.0041_leaving").closed("c.tenant_id")
    ready = f"{calendars.NEW_READY} AND NOT {closed}"
    return [
        calendars._queue(f"c.tenant_id = {TENANT} AND", ready, "request_calendar_sync", "void"),
        calendars._queue("", ready, "queue_calendar_syncs", "integer"),
    ]


def upgrade() -> None:
    for definition in definitions():
        assert definition.count(BEFORE) == 1  # noqa: S101 - or this would silently do nothing
        op.execute(definition.replace(BEFORE, AFTER))


def downgrade() -> None:
    for definition in definitions():
        op.execute(definition)
