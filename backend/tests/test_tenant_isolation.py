"""The six isolation requirements in docs/DATABASE.md, run against real PostgreSQL."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Table, delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.database import Database
from app.models import (
    Assistant,
    AssistantPermission,
    Base,
    Membership,
    OutboxEvent,
    Service,
    Tenant,
    User,
)
from app.services.outbox import enqueue_account_email

TENANT_SETTING = "NULLIF(current_setting('app.tenant_id'::text, true), ''::text)::uuid"
# Tables without row-level security. Adding one here is a security decision.
GLOBAL_TABLES = {
    "users",
    "user_sessions",
    "email_tokens",
    "second_steps",  # a person's, not a business's; the key is sealed
    "recovery_codes",
    "terms_agreements",  # which version a person agreed to, and when
    "industry_templates",
    "plans",  # the price levels, the same for everyone
    # What the operator did on the admin page. It names a business but is no way to reach one.
    "platform_access_log",
    "platform_spend",  # one total per day, with nothing about any business
    "alembic_version",
    "webhook_events",  # provider ids only, written before the business is known
}
# Policies beyond `tenant_isolation`. Adding one here is a security decision.
EXTRA_POLICIES = {
    ("memberships", "own_memberships", "SELECT", "public"),
    ("tenants", "own_tenants", "SELECT", "public"),
    ("outbox_events", "account_email", "INSERT", "vea_app"),
    ("outbox_events", "worker", "ALL", "vea_owner"),  # not available to the application role
    ("phone_numbers", "number_lookup", "SELECT", "vea_owner"),  # for tenant_for_number only
    # For invoice_for_payment_link and tenant_for_payment_account only.
    ("payment_links", "link_lookup", "SELECT", "vea_owner"),
    ("payment_accounts", "account_lookup", "SELECT", "vea_owner"),
    # For subscription_for_unsubscribe_link and newsletter_for_files only.
    ("newsletter_subscriptions", "link_lookup", "SELECT", "vea_owner"),
    ("newsletters", "files_lookup", "SELECT", "vea_owner"),
    # For erase_expired_call_transcripts only.
    ("calls", "transcript_retention", "ALL", "vea_owner"),
    ("conversations", "transcript_retention", "ALL", "vea_owner"),
    ("messages", "transcript_retention", "ALL", "vea_owner"),
    # For queue_missing_embeddings only: reads passages to find those without numbers.
    ("knowledge_chunks", "embedding_sweep", "SELECT", "vea_owner"),
    # For request_calendar_sync and queue_calendar_syncs only: finds connections to sync.
    ("calendar_connections", "calendar_sweep", "SELECT", "vea_owner"),
    # And which accounts still hold events written for appointments, to remove them.
    ("calendar_event_links", "calendar_sweep", "SELECT", "vea_owner"),
    # For queue_briefings only: finds businesses whose briefing time has come.
    ("business_profiles", "briefing_sweep", "SELECT", "vea_owner"),
    # For queue_automations only: finds scheduled ones whose time has come.
    ("automations", "automation_sweep", "SELECT", "vea_owner"),
    # For queue_supplies only: finds supplies whose day has come.
    ("supplies", "supply_sweep", "SELECT", "vea_owner"),
    # For tenant_for_zapier_key only: which business holds a key, by its hash.
    ("zapier_connections", "key_lookup", "SELECT", "vea_owner"),
    # For platform_businesses only: the operator's list of businesses, with totals.
    ("tenants", "platform_admin", "SELECT", "vea_owner"),
    ("subscriptions", "platform_admin", "SELECT", "vea_owner"),  # and queue_billing_checks
    ("tenant_spend", "platform_admin", "SELECT", "vea_owner"),
    ("newsletter_pauses", "platform_admin", "SELECT", "vea_owner"),
}
# Functions that run with the owner's rights. Adding one here is a security decision.
OWNER_FUNCTIONS = {
    "claim_outbox_events",
    "erase_business",  # only one its owner deleted, once its 30 days are over
    "erase_expired_call_transcripts",
    "queue_automations",
    "queue_erasures",
    "queue_supplies",
    "queue_missing_embeddings",
    "queue_briefings",
    "queue_billing_checks",
    "queue_calendar_syncs",
    "request_calendar_sync",
    "finish_outbox_event",
    "overdue_outbox_events",  # only a count
    "forget_finished_work",  # only a count
    "bought_numbers",  # likewise
    "platform_businesses",  # both refuse a session the operator hasn't unlocked, and log
    "platform_change_plan",
    "tenant_for_number",
    "tenant_for_payment_account",
    "tenant_for_zapier_key",
    "invoice_for_payment_link",
    "newsletter_for_files",
    "subscription_for_unsubscribe_link",
}
TENANT_TABLES = sorted(
    (t for t in Base.metadata.tables.values() if t.name not in GLOBAL_TABLES),
    key=lambda t: t.name,
)


@dataclass(frozen=True)
class Business:
    tenant_id: UUID
    user_id: UUID
    assistant_id: UUID
    conversation_id: UUID
    phone_number_id: UUID
    customer_id: UUID
    call_id: UUID
    document_id: UUID
    knowledge_id: UUID
    appointment_id: UUID
    connection_id: UUID
    automation_id: UUID
    newsletter_id: UUID
    supplier_id: UUID
    supply_id: UUID
    order_id: UUID
    zapier_id: UUID
    subscription_id: UUID


# One valid row per table. A new tenant table without an entry here fails the tests.
ROWS: dict[str, Callable[[Business], dict[str, Any]]] = {
    "tenants": lambda b: {"id": b.tenant_id, "name": "Example"},
    "memberships": lambda b: {"user_id": b.user_id, "role": "owner"},
    "invitations": lambda b: {
        "email": "colleague@example.com",
        "role": "member",
        "expires_at": datetime(2027, 1, 1, tzinfo=UTC),
        "invited_by": b.user_id,
    },
    "business_profiles": lambda b: {"display_name": "Example", "timezone": "America/Chicago"},
    "business_hours": lambda b: {"weekday": 0, "opens_at": time(9), "closes_at": time(17)},
    "business_closures": lambda b: {"starts_on": date(2027, 1, 1), "ends_on": date(2027, 1, 1)},
    "services": lambda b: {"name": "Standard", "price_type": "fixed", "price_minor": 12000},
    "faqs": lambda b: {"question": "Do you deliver?", "answer": "Yes."},
    "assistants": lambda b: {"id": b.assistant_id, "name": "Ava"},
    "assistant_permissions": lambda b: {
        "assistant_id": b.assistant_id,
        "tool_key": "list_services",
        "mode": "allow",
    },
    "audit_log": lambda b: {"actor_type": "system", "action": "example"},
    "conversations": lambda b: {"id": b.conversation_id, "user_id": b.user_id},
    "messages": lambda b: {
        "conversation_id": b.conversation_id,
        "sequence": 1,
        "role": "user",
        "content": [{"type": "text", "text": "Hello"}],
    },
    "usage_events": lambda b: {
        "provider": "example",
        "metric": "input_tokens",
        "quantity": 10,
        "unit_cost_micros": 4,
        "cost_micros": 40,
        "source_type": "conversation",
    },
    "subscriptions": lambda b: {
        "plan_key": "executive",
        "started_at": datetime(2027, 1, 1, tzinfo=UTC),
    },
    "billing_accounts": lambda b: {"customer_id": f"cus_{b.tenant_id.hex}"},
    "extra_minute_charges": lambda b: {
        "provider_subscription_id": "sub_example",
        "period_starts_at": datetime(2027, 1, 1, tzinfo=UTC),
        "period_ends_at": datetime(2027, 2, 1, tzinfo=UTC),
        "included_minutes": 100,
        "minute_cents": 35,
    },
    "tenant_spend": lambda b: {"day": date(2027, 1, 1), "cost_micros": 40},
    "outbox_events": lambda b: {"kind": "example", "payload": {}, "dedupe_key": "1"},
    # Random, because a number can be active for only one business at a time.
    "phone_numbers": lambda b: {
        "id": b.phone_number_id,
        "e164": f"+1999{b.tenant_id.int % 10**10:010d}",
    },
    "customers": lambda b: {"id": b.customer_id},
    "customer_contacts": lambda b: {
        "customer_id": b.customer_id,
        "kind": "phone",
        "value": "+13125550100",
    },
    "customer_notes": lambda b: {"customer_id": b.customer_id, "body": "Prefers mornings."},
    "appointments": lambda b: {
        "id": b.appointment_id,
        "customer_id": b.customer_id,
        "call_id": b.call_id,
        "title": "Standard home clean",
        "starts_at": datetime(2027, 1, 4, 16, tzinfo=UTC),
        "ends_at": datetime(2027, 1, 4, 18, tzinfo=UTC),
        "held_until": datetime(2027, 1, 4, 18, tzinfo=UTC),
        "status": "pending",
        "source": "assistant",
    },
    "tasks": lambda b: {
        "customer_id": b.customer_id,
        "call_id": b.call_id,
        "title": "Call back",
        "source": "call",
    },
    "leads": lambda b: {
        "customer_id": b.customer_id,
        "call_id": b.call_id,
        "title": "Deep clean",
        "source": "call",
    },
    "answering_rules": lambda b: {"transfer_number": "+13125550100", "transfer_when": "always"},
    "owner_lines": lambda b: {
        "user_id": b.user_id,
        "phone": "+13125550100",
        "pin_hash": "not-a-real-hash",
    },
    "call_summaries": lambda b: {"call_id": b.call_id, "source": "silent", "summary": "Hung up."},
    "approval_requests": lambda b: {"call_id": b.call_id, "kind": "booking", "details": "Friday"},
    "document_settings": lambda b: {"tax_rate_bp": 825},
    "billing_documents": lambda b: {
        "id": b.document_id,
        "kind": "quote",
        "customer_id": b.customer_id,
        "call_id": b.call_id,
        "source": "assistant",
        "tax_label": "Sales tax",
        "tax_rate_bp": 0,
    },
    "document_lines": lambda b: {
        "document_id": b.document_id,
        "position": 1,
        "description": "Deep clean",
        "quantity": 1,
        "unit_price_cents": 22000,
        "line_total_cents": 22000,
        "price_exception": False,
    },
    "payment_accounts": lambda b: {"mode": "mock", "account_id": f"acct_{b.tenant_id.hex}"},
    "payment_links": lambda b: {"document_id": b.document_id, "token": b.tenant_id.hex * 2},
    "invoice_payments": lambda b: {
        "document_id": b.document_id,
        "mode": "mock",
        "account_id": "acct_example",
        "session_id": f"cs_{b.tenant_id.hex}",
        "currency": "USD",
        "amount_cents": 1000,
        "fee_cents": 10,
    },
    "document_sends": lambda b: {"document_id": b.document_id, "to_email": "a@example.com"},
    "email_messages": lambda b: {
        "customer_id": b.customer_id,
        "appointment_id": b.appointment_id,
        "call_id": b.call_id,
        "category": "owner",
        "to_email": "a@example.com",
        "subject": "Hello",
        "body": "Hello.",
    },
    "setup_steps": lambda b: {"step": "voice", "choice": "done"},
    "email_rules": lambda b: {"category": "appointment_reminder", "mode": "send"},
    "automations": lambda b: {
        "id": b.automation_id,
        "name": "Thank them",
        "trigger": "customer_added",
        "action": "add_task",
        "settings": {"title": "Say hello"},
    },
    "automation_runs": lambda b: {
        "automation_id": b.automation_id,
        "event_key": "1",
        "customer_id": b.customer_id,
        "depth": 1,
        "due_at": datetime(2027, 1, 1, tzinfo=UTC),
    },
    "call_consents": lambda b: {
        "number": "+13125550142",
        "status": "agreed",
        "how": "In person",
        "timezone": "America/Chicago",
        "agreed_at": datetime(2027, 1, 1, tzinfo=UTC),
    },
    "outbound_rules": lambda b: {},
    "outbound_calls": lambda b: {
        "customer_id": b.customer_id,
        "number": "+13125550142",
        "purpose": "invoice",
        "document_id": b.document_id,
        "call_id": b.call_id,
        "appointment_id": None,
    },
    "newsletter_subscriptions": lambda b: {
        "id": b.subscription_id,
        "email": "a@example.com",
        "token": b.tenant_id.hex * 2,
        "how": "In person",
        "agreed_at": datetime(2027, 1, 1, tzinfo=UTC),
    },
    "newsletters": lambda b: {
        "id": b.newsletter_id,
        "kind": "newsletter",
        "subject": "Spring news",
        "heading": "Spring news",
        "body": "Hello.",
        "files_token": b.tenant_id.hex * 2,
    },
    "newsletter_sends": lambda b: {
        "newsletter_id": b.newsletter_id,
        "subscription_id": b.subscription_id,
        "batch": 0,
    },
    "newsletter_pauses": lambda b: {"reason": "bounces", "emails": 100, "harmed": 5},
    "suppliers": lambda b: {
        "id": b.supplier_id,
        "name": "Harbor Paper",
        "order_by": "phone",
        "phone": "+13125550100",
    },
    "supplies": lambda b: {
        "id": b.supply_id,
        "supplier_id": b.supplier_id,
        "name": "Paper towels",
        "quantity": 1,
    },
    "supply_orders": lambda b: {
        "id": b.order_id,
        "supplier_id": b.supplier_id,
        "supplier_name": "Harbor Paper",
    },
    "supply_order_lines": lambda b: {
        "order_id": b.order_id,
        "supply_id": b.supply_id,
        "position": 0,
        "name": "Paper towels",
        "quantity": 1,
    },
    "quickbooks_connections": lambda b: {
        "mode": "mock",
        "company_id": "1",
        "company_name": "Example",
        "credentials": b"sealed",
        "connected_at": datetime(2027, 1, 1, tzinfo=UTC),
    },
    "quickbooks_customers": lambda b: {"customer_id": b.customer_id, "quickbooks_id": "1"},
    "quickbooks_invoices": lambda b: {"document_id": b.document_id},
    "zapier_connections": lambda b: {
        "id": b.zapier_id,
        "key_hash": b.tenant_id.hex * 2,
        "key_ending": "abcd",
    },
    "zapier_hooks": lambda b: {
        "connection_id": b.zapier_id,
        "event": "lead_added",
        "target_url": "https://hooks.zapier.com/hooks/standard/1/a",
    },
    "knowledge_documents": lambda b: {
        "id": b.knowledge_id,
        "title": "Handbook",
        "filename": "handbook.txt",
        "content_type": "text/plain",
        "size_bytes": 5,
        "content": b"Hello",
        "sha256": "0" * 64,
        "character_count": 5,
        "chunk_count": 1,
    },
    "knowledge_chunks": lambda b: {"document_id": b.knowledge_id, "position": 0, "text": "Hello"},
    "calendar_connections": lambda b: {
        "id": b.connection_id,
        "provider": "apple",
        "account_name": "owner@example.com",
        "credentials": b"sealed",
        "write_calendar_id": "https://caldav.icloud.com/1/calendars/home/",
    },
    "calendar_busy_times": lambda b: {
        "connection_id": b.connection_id,
        "starts_at": datetime(2027, 1, 4, 16, tzinfo=UTC),
        "ends_at": datetime(2027, 1, 4, 17, tzinfo=UTC),
    },
    "calendar_event_links": lambda b: {
        "appointment_id": b.appointment_id,
        "connection_id": b.connection_id,
        "calendar_id": "https://caldav.icloud.com/1/calendars/home/",
        "event_id": "https://caldav.icloud.com/1/calendars/home/a.ics",
        "starts_at": datetime(2027, 1, 4, 16, tzinfo=UTC),
        "ends_at": datetime(2027, 1, 4, 18, tzinfo=UTC),
        "pushed_version": datetime(2027, 1, 1, tzinfo=UTC),
    },
    "calls": lambda b: {
        "id": b.call_id,
        "phone_number_id": b.phone_number_id,
        "customer_id": b.customer_id,
        "conversation_id": b.conversation_id,
        "provider_call_id": "CA" + "0" * 32,
        "transcript_expires_at": datetime(2027, 1, 1, tzinfo=UTC),
    },
}


def tenant_column(table: Table) -> Any:
    return table.c.id if table.name == "tenants" else table.c.tenant_id


def row(table: Table, business: Business) -> dict[str, Any]:
    values = ROWS[table.name](business)
    return values if table.name == "tenants" else values | {"tenant_id": business.tenant_id}


async def create_business(database: Database) -> Business:
    """A business with one row in every tenant table, written as the application role."""
    business = Business(
        tenant_id=uuid4(),
        user_id=uuid4(),
        assistant_id=uuid4(),
        conversation_id=uuid4(),
        phone_number_id=uuid4(),
        customer_id=uuid4(),
        call_id=uuid4(),
        document_id=uuid4(),
        knowledge_id=uuid4(),
        appointment_id=uuid4(),
        connection_id=uuid4(),
        automation_id=uuid4(),
        newsletter_id=uuid4(),
        supplier_id=uuid4(),
        supply_id=uuid4(),
        order_id=uuid4(),
        zapier_id=uuid4(),
        subscription_id=uuid4(),
    )
    async with database.tenant_session(business.tenant_id) as session:
        await session.execute(
            insert(User).values(
                id=business.user_id,
                email=f"{business.user_id}@example.com",
                password_hash="not-a-real-hash",
                full_name="Test Person",
            )
        )
        for table in Base.metadata.sorted_tables:
            if table.name not in GLOBAL_TABLES:
                await session.execute(insert(table).values(row(table, business)))
    return business


def is_rls_violation(error: DBAPIError) -> bool:
    return "violates row-level security policy" in str(error.orig)


def is_permission_denied(error: DBAPIError) -> bool:
    return "permission denied" in str(error.orig)


# 1. Every tenant table is protected, according to the database itself.


async def test_every_table_is_protected_or_explicitly_global(owner: AsyncConnection) -> None:
    rows = await owner.execute(
        text(
            "SELECT relname, relrowsecurity AND relforcerowsecurity FROM pg_class "
            "WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p')"
        )
    )
    unprotected = {name for name, protected in rows if not protected}
    assert unprotected == GLOBAL_TABLES


async def test_global_tables_hold_no_tenant_id(owner: AsyncConnection) -> None:
    rows = await owner.execute(
        text(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'tenant_id'"
        )
    )
    assert GLOBAL_TABLES.isdisjoint(rows.scalars())


async def test_every_tenant_table_has_the_standard_policy(owner: AsyncConnection) -> None:
    rows = (
        await owner.execute(
            text(
                "SELECT tablename, policyname, cmd, roles::text[], qual, with_check "
                "FROM pg_policies WHERE schemaname = 'public'"
            )
        )
    ).all()
    standard = {r.tablename: r for r in rows if r.policyname == "tenant_isolation"}
    assert standard.keys() == {t.name for t in TENANT_TABLES}
    for table in TENANT_TABLES:
        policy = standard[table.name]
        expected = f"({tenant_column(table).name} = ({TENANT_SETTING}))"
        assert policy.cmd == "ALL"
        assert normalise(policy.qual) == normalise(expected)
        assert normalise(policy.with_check) == normalise(expected)

    extra = [r for r in rows if r.policyname != "tenant_isolation"]
    assert {(r.tablename, r.policyname, r.cmd, *r.roles) for r in extra} == EXTRA_POLICIES


async def test_owner_functions_are_listed_and_locked_down(owner: AsyncConnection) -> None:
    rows = (
        await owner.execute(
            text(
                "SELECT p.proname, p.proconfig, "
                "has_function_privilege('public', p.oid, 'EXECUTE') AS open_to_all "
                "FROM pg_proc p WHERE p.prosecdef "
                "AND p.pronamespace = 'public'::regnamespace"
            )
        )
    ).all()
    assert {r.proname for r in rows} == OWNER_FUNCTIONS
    for function in rows:
        # A caller-controlled search_path could swap in other tables.
        assert function.proconfig == ['search_path=""']
        assert not function.open_to_all


async def test_queued_account_email_cannot_be_read_back(database: Database) -> None:
    async with database.system_session() as session:
        await enqueue_account_email(session, "private@example.com", "reset")
        assert (await session.execute(select(OutboxEvent.id))).all() == []
    business = await create_business(database)
    with pytest.raises(DBAPIError) as caught:
        # Work with no tenant is for account email only, never from inside a business.
        async with database.tenant_session(business.tenant_id) as session:
            await enqueue_account_email(session, "private@example.com", "reset")
    assert is_rls_violation(caught.value)


def normalise(expression: str) -> str:
    return expression.replace("(", "").replace(")", "").replace(" ", "")


# 2. One business cannot touch another's rows.


@pytest.mark.parametrize("table", TENANT_TABLES, ids=lambda t: t.name)
async def test_other_tenants_rows_are_out_of_reach(database: Database, table: Table) -> None:
    mine, theirs = await create_business(database), await create_business(database)
    column = tenant_column(table)

    async with database.tenant_session(mine.tenant_id) as session:
        # No WHERE clause: this is the mistake the policy exists to contain.
        visible = set((await session.execute(select(column))).scalars())
    assert visible == {mine.tenant_id}

    for statement in (
        update(table).where(column == theirs.tenant_id).values(created_at=func.now()),
        delete(table).where(column == theirs.tenant_id),
    ):
        try:
            async with database.tenant_session(mine.tenant_id) as session:
                result = await session.execute(statement.returning(table.c.id))
                assert result.all() == []
        except DBAPIError as error:
            assert is_permission_denied(error)  # the role lacks the right entirely

    with pytest.raises(DBAPIError) as caught:
        async with database.tenant_session(mine.tenant_id) as session:
            values = row(table, theirs)
            if table.name == "tenants":
                values["id"] = uuid4()
            await session.execute(insert(table).values(values))
    assert is_rls_violation(caught.value)

    async with database.tenant_session(theirs.tenant_id) as session:
        assert await session.scalar(select(func.count()).select_from(table)) == 1


async def test_a_row_cannot_be_moved_to_another_tenant(database: Database) -> None:
    mine, theirs = await create_business(database), await create_business(database)
    with pytest.raises(DBAPIError) as caught:
        async with database.tenant_session(mine.tenant_id) as session:
            await session.execute(update(Service).values(tenant_id=theirs.tenant_id))
    assert is_rls_violation(caught.value)


# 3. Without context there is nothing to see.


@pytest.mark.parametrize("table", TENANT_TABLES, ids=lambda t: t.name)
async def test_no_context_means_no_rows(database: Database, table: Table) -> None:
    business = await create_business(database)
    async with database._engine.connect() as connection:  # deliberately bypasses the helper
        assert (await connection.execute(select(table.c.id))).all() == []
    with pytest.raises(DBAPIError) as caught:
        async with database._engine.begin() as connection:
            await connection.execute(insert(table).values(row(table, business)))
    assert is_rls_violation(caught.value)


async def test_a_user_lists_only_their_own_businesses(database: Database) -> None:
    mine, theirs = await create_business(database), await create_business(database)
    async with database.user_session(mine.user_id) as session:
        assert list(await session.scalars(select(Tenant.id))) == [mine.tenant_id]
        assert list(await session.scalars(select(Membership.tenant_id))) == [mine.tenant_id]
        assert list(await session.scalars(select(Service.id))) == []

    # Belonging to a second business does not mix it into the first one's context.
    async with database.tenant_session(theirs.tenant_id) as session:
        session.add(Membership(tenant_id=theirs.tenant_id, user_id=mine.user_id, role="member"))
    async with database.user_session(mine.user_id) as session:
        assert set(await session.scalars(select(Tenant.id))) == {mine.tenant_id, theirs.tenant_id}
    async with database.tenant_session(mine.tenant_id, user_id=mine.user_id) as session:
        assert list(await session.scalars(select(Tenant.id))) == [mine.tenant_id]
        assert list(await session.scalars(select(Membership.tenant_id))) == [mine.tenant_id]


async def test_a_disabled_member_no_longer_sees_the_business(database: Database) -> None:
    business = await create_business(database)
    async with database.tenant_session(business.tenant_id) as session:
        await session.execute(update(Membership).values(status="disabled"))
    async with database.user_session(business.user_id) as session:
        assert list(await session.scalars(select(Tenant.id))) == []


# 4. Context never outlives its transaction on a shared connection.


async def test_context_does_not_leak_through_the_pool(database: Database) -> None:
    business = await create_business(database)
    backend = select(func.pg_backend_pid())
    context = select(
        func.current_setting("app.tenant_id", True), func.current_setting("app.user_id", True)
    )

    async with database.tenant_session(business.tenant_id, user_id=business.user_id) as session:
        first = await session.scalar(backend)
        assert (await session.execute(context)).one() == (
            str(business.tenant_id),
            str(business.user_id),
        )
    async with database._engine.connect() as connection:
        assert await connection.scalar(backend) == first  # really the same connection
        assert not any((await connection.execute(context)).one())

    with pytest.raises(RuntimeError, match="request failed"):
        async with database.tenant_session(business.tenant_id, user_id=business.user_id):
            raise RuntimeError("request failed")
    async with database._engine.connect() as connection:
        assert await connection.scalar(backend) == first
        assert not any((await connection.execute(context)).one())


async def test_concurrent_requests_keep_their_own_context(database: Database) -> None:
    businesses = [await create_business(database) for _ in range(4)]

    async def visible(business: Business) -> bool:
        async with database.tenant_session(business.tenant_id) as session:
            rows = await session.scalars(select(Service.tenant_id))
            return list(rows) == [business.tenant_id]

    assert all(await asyncio.gather(*(visible(b) for b in businesses * 10)))


async def test_no_work_is_possible_after_a_manual_commit(database: Database) -> None:
    business = await create_business(database)
    with pytest.raises(InvalidRequestError):
        async with database.tenant_session(business.tenant_id) as session:
            await session.commit()
            await session.execute(select(Service))


async def test_errors_do_not_contain_row_values(database: Database) -> None:
    business = await create_business(database)
    with pytest.raises(IntegrityError) as caught:
        async with database.tenant_session(business.tenant_id) as session:
            session.add(
                Service(tenant_id=business.tenant_id, name="private-name", price_type="fixed")
            )
    assert "private-name" not in str(caught.value)


# 5. Relationships cannot cross tenants.


async def test_a_child_cannot_reference_another_tenants_parent(database: Database) -> None:
    mine, theirs = await create_business(database), await create_business(database)
    with pytest.raises(IntegrityError, match="foreign key"):
        async with database.tenant_session(mine.tenant_id) as session:
            session.add(
                AssistantPermission(
                    tenant_id=mine.tenant_id,
                    assistant_id=theirs.assistant_id,
                    tool_key="get_business_info",
                    mode="allow",
                )
            )


async def test_foreign_keys_between_tenant_tables_include_the_tenant(
    owner: AsyncConnection,
) -> None:
    rows = await owner.execute(
        text(
            "SELECT c.conname, p.relname AS parent, "
            "  ARRAY(SELECT a.attname::text FROM unnest(c.conkey) k "
            "    JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k) AS columns "
            "FROM pg_constraint c JOIN pg_class p ON p.oid = c.confrelid "
            "WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace"
        )
    )
    parents = {t.name for t in TENANT_TABLES}
    checked = [r for r in rows if r.parent in parents]
    assert checked
    assert [r.conname for r in checked if "tenant_id" not in r.columns] == []


# 6. The application role is restricted.


async def test_application_role_is_restricted(database: Database) -> None:
    async with database._engine.connect() as connection:
        role = (
            await connection.execute(
                text(
                    "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, "
                    "rolreplication FROM pg_roles WHERE rolname = current_user"
                )
            )
        ).one()
        assert role.rolname == "vea_app"
        assert not any(role[1:])
        memberships = "SELECT count(*) FROM pg_auth_members WHERE member = current_user::regrole"
        assert await connection.scalar(text(memberships)) == 0
        owned = "SELECT count(*) FROM pg_class WHERE relowner = current_user::regrole"
        assert await connection.scalar(text(owned)) == 0
        can_create = "SELECT has_schema_privilege('public', 'CREATE')"
        assert await connection.scalar(text(can_create)) is False


async def test_application_role_has_only_the_expected_rights(database: Database) -> None:
    read_write = {"SELECT", "INSERT", "UPDATE"}
    expected = {t.name: read_write | {"DELETE"} for t in TENANT_TABLES}
    expected |= {"tenants": read_write, "users": read_write}
    expected |= {"audit_log": {"SELECT", "INSERT"}, "outbox_events": {"SELECT", "INSERT"}}
    expected |= {"user_sessions": expected["services"], "email_tokens": expected["services"]}
    expected |= {
        t: expected["services"] for t in ("second_steps", "recovery_codes", "terms_agreements")
    }
    expected |= {"industry_templates": {"SELECT"}, "plans": {"SELECT"}}
    expected |= {"conversations": read_write, "tenant_spend": read_write}
    expected |= {"platform_spend": read_write, "phone_numbers": read_write, "calls": read_write}
    expected |= {"call_summaries": {"SELECT", "INSERT"}, "approval_requests": read_write}
    expected |= {"answering_rules": read_write}
    expected |= {"leads": read_write}  # closed as lost, never deleted
    expected |= {"appointments": read_write}  # cancelled or declined, never deleted
    # Settings and emails are kept; only drafts are deleted, which the service checks.
    expected |= {"document_settings": read_write, "document_sends": read_write}
    expected |= {
        "email_messages": read_write,
        "email_rules": read_write,
    }  # discarded, never deleted
    expected |= {"webhook_events": {"SELECT", "INSERT"}, "billing_accounts": {"SELECT", "INSERT"}}
    expected |= {"extra_minute_charges": read_write}
    # Kept as the record of money received; a link never changes.
    expected |= {"payment_accounts": read_write, "invoice_payments": read_write}
    expected |= {"payment_links": {"SELECT", "INSERT"}}
    # Who asked to stop is never forgotten, and what was sent counts towards the plan's limit.
    expected |= {"newsletter_subscriptions": read_write, "newsletter_sends": read_write}
    expected |= {"newsletter_pauses": read_write}  # lifted, never deleted
    # Who agreed to calls, and each call made: kept as the record of what was allowed.
    expected |= {t: read_write for t in ("call_consents", "outbound_rules", "outbound_calls")}
    expected |= {"platform_access_log": {"SELECT", "INSERT"}}
    expected |= {"messages": {"SELECT", "INSERT"}, "usage_events": {"SELECT", "INSERT"}}
    async with database._engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
                "WHERE grantee IN ('vea_app', 'PUBLIC') AND table_schema = 'public'"
            )
        )
        actual: dict[str, set[str]] = {}
        for name, privilege in rows:
            actual.setdefault(name, set()).add(privilege)
    assert actual == expected


# Rules the assistant will rely on.


@pytest.mark.parametrize(
    "values",
    [
        {"price_type": "fixed", "price_minor": None},
        {"price_type": "quote_only", "price_minor": 100},
        {"price_type": "fixed", "price_minor": -1},
        {"price_type": "negotiable", "price_minor": 100},
    ],
)
async def test_ambiguous_prices_are_refused(database: Database, values: dict[str, Any]) -> None:
    business = await create_business(database)
    with pytest.raises(IntegrityError, match="ck_services_price"):
        async with database.tenant_session(business.tenant_id) as session:
            session.add(Service(tenant_id=business.tenant_id, name="Example", **values))


async def test_generated_ids_and_defaults(database: Database) -> None:
    tenant_id = uuid4()
    async with database.tenant_session(tenant_id) as session:
        await session.execute(insert(Tenant).values(id=tenant_id, name="Example"))
        assistant = Assistant(tenant_id=tenant_id, name="Ava")
        session.add(assistant)
        await session.flush()
        assert assistant.id.version == 7
        assert assistant.personality == "professional"


async def test_no_plan_made_for_one_business_is_kept_for_another(database: Database) -> None:
    """A plan that suits a small business can be a hundred times slower for a large one."""
    for _ in range(8):  # PostgreSQL considers keeping one after five
        async with database.tenant_session(uuid4()) as session:
            await session.execute(select(Service).limit(5))
    async with database.system_session() as session:
        kept = await session.scalar(
            text(
                "SELECT count(*) FROM pg_prepared_statements "
                "WHERE statement LIKE 'SELECT services.%'"
            )
        )
    assert kept == 0
