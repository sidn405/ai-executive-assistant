"""One plain row for each kind of record that the demonstration business doesn't start with."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Base

NOTE = b"Parking is behind the shop."


async def plant(session: AsyncSession, tenant_id: UUID, owner_id: UUID) -> None:
    """In the open session of that business. Each kind that has rows already is left alone."""
    tables = Base.metadata.tables
    now, unique = datetime.now(UTC), uuid4().hex
    later, number = now + timedelta(hours=1), "+13125550199"

    async def any_of(name: str) -> UUID:
        table = tables[name]
        found = await session.scalar(select(table.c.id).order_by(table.c.created_at).limit(1))
        assert found is not None, name
        return UUID(str(found))

    async def add(name: str, /, **values: Any) -> None:
        table = tables[name]
        if not await session.scalar(select(func.count()).select_from(table)):
            await session.execute(table.insert().values(tenant_id=tenant_id, **values))

    customer = await any_of("customers")
    document = await any_of("billing_documents")
    assistant = await any_of("assistants")
    span = {"starts_at": now, "ends_at": later}
    await add("answering_rules")
    await add(
        "appointments",
        title="Visit",
        held_until=later,
        status="confirmed",
        source="manual",
        customer_id=customer,
        **span,
    )
    await add("approval_requests", kind="other", details="Something")
    await add("assistant_permissions", assistant_id=assistant, tool_key="x", mode="ask")
    await add(
        "automations",
        name="Rule",
        trigger="customer_added",
        action="add_task",
        settings={"title": "Call"},
    )
    await add(
        "automation_runs",
        automation_id=await any_of("automations"),
        event_key="x",
        depth=1,
        due_at=now,
    )
    await add("business_closures", starts_on=date(2027, 1, 1), ends_on=date(2027, 1, 1))
    await add(
        "call_consents",
        number=number,
        status="agreed",
        how="In person",
        agreed_at=now,
        timezone="America/Chicago",
    )
    await add("conversations", channel="phone", title="A caller's words")
    conversation = await any_of("conversations")
    await add(
        "messages",
        conversation_id=conversation,
        sequence=1,
        role="user",
        content=[{"type": "text", "text": "Hello"}],
    )
    await add(
        "calls",
        phone_number_id=await any_of("phone_numbers"),
        customer_id=customer,
        conversation_id=conversation,
        provider_call_id=unique,
        from_number=number,
        transcript_expires_at=later,
    )
    call = await any_of("calls")
    await add("call_summaries", call_id=call, source="mock", summary="They called")
    await add(
        "calendar_connections",
        provider="mock",
        account_name="Practice",
        credentials=b"SEALED-CREDENTIALS",
    )
    calendar = await any_of("calendar_connections")
    await add("calendar_busy_times", connection_id=calendar, **span)
    await add(
        "calendar_event_links",
        appointment_id=await any_of("appointments"),
        connection_id=calendar,
        calendar_id="c",
        event_id="e",
        pushed_version=now,
        **span,
    )
    await add("customer_notes", customer_id=customer, body="Has a dog")
    await add("document_sends", document_id=document, to_email="dana@example.org")
    await add(
        "email_messages",
        category="owner",
        to_email="dana@example.org",
        subject="Hello",
        body="Hello",
    )
    await add("email_rules", category="appointment_reminder", mode="off")
    await add(
        "extra_minute_charges",
        provider_subscription_id=unique,
        period_starts_at=now,
        period_ends_at=later,
        included_minutes=1,
        minute_cents=35,
    )
    await add(
        "invoice_payments",
        document_id=document,
        mode="mock",
        account_id="a",
        session_id=unique,
        currency="USD",
        amount_cents=100,
        fee_cents=1,
    )
    await add(
        "knowledge_documents",
        title="Parking",
        filename="../../parking.txt",
        content_type="text/plain",
        size_bytes=len(NOTE),
        content=NOTE,
        sha256="0" * 64,
        character_count=len(NOTE),
        chunk_count=1,
    )
    await add(
        "knowledge_chunks",
        document_id=await any_of("knowledge_documents"),
        position=0,
        text=NOTE.decode(),
    )
    await add("setup_steps", step="voice", choice="done")
    await add("leads", customer_id=customer, title="Office", source="manual")
    await add("newsletter_pauses", reason="bounces", emails=100, harmed=5)
    await add(
        "outbound_calls",
        customer_id=customer,
        number=number,
        purpose="information",
        objective="Ask for the form",
        objective_checked_at=now,
    )
    await add("outbound_rules")
    await add("owner_lines", user_id=owner_id, phone=number, pin_hash="HASHED-PIN")
    await add("quickbooks_customers", customer_id=customer, quickbooks_id="7")
    await add("quickbooks_invoices", document_id=document)
    await add("suppliers", name="Paper Co", order_by="phone", phone=number)
    supplier = await any_of("suppliers")
    await add("supplies", supplier_id=supplier, name="Towels", quantity=2)
    await add("supply_orders", supplier_id=supplier, supplier_name="Paper Co")
    await add(
        "supply_order_lines",
        order_id=await any_of("supply_orders"),
        supply_id=await any_of("supplies"),
        position=0,
        name="Towels",
        quantity=2,
    )
    await add("tasks", title="Call back", source="manual")
    await add("tenant_spend", day=now.date(), cost_micros=5)
    await add(
        "usage_events",
        provider="mock",
        metric="tokens",
        quantity=1,
        unit_cost_micros=1,
        cost_micros=1,
        source_type="conversation",
    )
    await add(
        "zapier_hooks",
        connection_id=await any_of("zapier_connections"),
        event="lead_added",
        target_url="https://hooks.zapier.com/SECRET-HOOK/",
    )
