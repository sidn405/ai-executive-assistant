"""Emails to customers: nothing leaves without a person's approval or a rule for its category."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from app.models import AuditEntry, EmailMessage, OutboxEvent
from app.services import customer_emails, outbox
from tests.browser import Auth
from tests.chat import ask, new_chat, says, use_model, uses
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_appointments import at, next_monday, standard, told
from tests.test_call_summaries import Counting, call, summarised

DANA = "dana@example.org"


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def demo(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_demo(auth)
    yield shop
    await shop.http.aclose()


@pytest.fixture
async def number(line: Line, demo: Shop) -> str:
    number = new_number()
    await give_number(line.database, demo.id, number)
    return number


async def send(shop: Shop, method: str, path: str, status: int, **body: Any) -> Any:
    response = await shop.http.request(method, path, json=body or None)
    assert response.status_code == status, response.text
    return response.json() if response.content else None


async def customer(shop: Shop, name: str = "Dana Whitfield", email: str | None = DANA) -> str:
    made = await send(shop, "POST", "customers", 201, display_name=name, email=email)
    return made["id"]  # type: ignore[no-any-return]


async def rule(shop: Shop, category: str, mode: str) -> dict[str, str]:
    return await send(shop, "PUT", "emails/rules", 200, category=category, mode=mode)  # type: ignore[no-any-return]


async def book(shop: Shop, customer_id: str, day: date, hour: int = 10) -> dict[str, Any]:
    return await send(  # type: ignore[no-any-return]
        shop,
        "POST",
        "appointments",
        201,
        service_id=await standard(shop),
        customer_id=customer_id,
        starts_at=at(hour, day=day).isoformat(),
    )


async def audit(line: Line, shop: Shop) -> list[tuple[str, str, Any]]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        rows = await session.execute(
            select(AuditEntry.action, AuditEntry.actor_type, AuditEntry.changes)
            .where(AuditEntry.action.like("email.%"))
            .order_by(AuditEntry.id)
        )
        return [tuple(r) for r in rows.all()]


async def test_an_owner_writes_edits_and_sends_an_email_once(
    auth: Auth, line: Line, demo: Shop
) -> None:
    dana = await customer(demo)
    draft = await send(
        demo, "POST", "emails", 201, customer_id=dana, subject="Your keys", body="Spare set left."
    )
    assert (draft["status"], draft["to_email"], draft["category"]) == ("draft", DANA, "owner")
    assert draft["customer_name"] == "Dana Whitfield"
    assert await auth.emails(DANA) == []  # a draft sends nothing
    path = f"emails/{draft['id']}"
    edited = await send(demo, "PATCH", path, 200, body="The spare set is in the lockbox.")
    assert edited["body"] == "The spare set is in the lockbox."
    [waiting] = await demo.get("emails")
    assert waiting["id"] == draft["id"]
    sent = await send(demo, "POST", f"{path}/send", 200)
    assert sent["status"] == "queued" and sent["sent_by_rule"] is False
    [email] = await auth.emails(DANA)
    assert email["subject"] == "[MOCK] Your keys"
    assert email["text"] == "The spare set is in the lockbox."
    assert (email["sender_name"], email["reply_to"]) == (
        "Bright Harbor Cleaning",
        "hello@example.com",
    )
    assert (await demo.get(path))["status"] == "sent"
    assert await demo.get("emails") == []
    assert [e["id"] for e in await demo.get("emails?status=sent")] == [draft["id"]]
    # Sent: it can't change, be sent again or be discarded, and the job finds it sent.
    refused(await demo.http.patch(path, json={"body": "Changed"}), 409, "not_a_draft")
    refused(await demo.http.post(f"{path}/send"), 409, "not_a_draft")
    refused(await demo.http.post(f"{path}/discard"), 409, "not_a_draft")
    sent_again: list[str] = []
    await customer_emails.send(
        line.database, Counting(sent_again), UUID(demo.id), UUID(draft["id"])
    )
    assert sent_again == []
    # The mark lost after the provider sent it: the same key stops a second copy.
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(EmailMessage).values(status="queued", sent_at=None))
    await customer_emails.send(line.database, auth.worker._mailer, UUID(demo.id), UUID(draft["id"]))
    assert len(await auth.emails(DANA)) == 1
    # Straight away, to an address typed in, with nothing about the body in the audit log.
    now = await send(
        demo,
        "POST",
        "emails",
        201,
        to_email="Sam@Example.org",
        subject="Hi",
        body="Hello",
        send=True,
    )
    assert (now["to_email"], now["customer_id"]) == ("sam@example.org", None)
    assert len(await auth.emails("sam@example.org")) == 1
    logged = await audit(line, demo)
    assert [a for a, _, _ in logged] == [
        "email.write",
        "email.edit",
        "email.approve",
        "email.write",
        "email.approve",
    ]
    assert "lockbox" not in str(logged) and "Spare" not in str(logged)


async def test_drafts_are_discarded_and_bad_emails_refused(demo: Shop) -> None:
    sam = await customer(demo, "Sam Okafor", email=None)
    body = {"customer_id": sam, "subject": "Hi", "body": "Hello"}
    refused(await demo.http.post("emails", json=body), 422, "email_needed")
    for bad in (
        {"to_email": "not an address", "subject": "Hi", "body": "Hello"},
        {"to_email": "a@b.co", "subject": "Two\nlines", "body": "Hello"},
        {"to_email": "a@b.co", "subject": "Hi", "body": ""},
        {"to_email": "a@b.co", "subject": "Hi", "body": "x" * 10001},
        {"to_email": "a@b.co", "subject": "Hi", "body": "Hello", "category": "assistant"},
    ):
        assert (await demo.http.post("emails", json=bad)).status_code == 422, bad
    draft = await send(demo, "POST", "emails", 201, to_email="a@b.co", subject="Hi", body="Hello")
    gone = await send(demo, "POST", f"emails/{draft['id']}/discard", 200)
    assert gone["status"] == "discarded"
    refused(await demo.http.post(f"emails/{draft['id']}/send"), 409, "not_a_draft")
    assert await demo.get("emails") == []


async def test_appointment_emails_follow_the_rules(auth: Auth, line: Line, demo: Shop) -> None:
    dana = await customer(demo)
    day = next_monday()
    assert await demo.get("emails/rules") == {
        "appointment_confirmed": "off",
        "appointment_changed": "off",
        "appointment_reminder": "off",
    }
    await book(demo, dana, day, 9)  # off: nothing at all
    assert await demo.get("emails?status=all") == []
    # Draft: it waits for approval, and sends nothing until then.
    await rule(demo, "appointment_confirmed", "draft")
    made = await book(demo, dana, day, 12)
    [draft] = await demo.get("emails")
    assert (draft["category"], draft["appointment_id"]) == ("appointment_confirmed", made["id"])
    assert draft["subject"] == "Your appointment with Bright Harbor Cleaning is confirmed"
    when = f"{at(12, day=day):%A, %B} {day.day} at 12:00 PM"
    assert (
        f"Your Standard home clean appointment with Bright Harbor Cleaning on {when}"
        in (draft["body"])
    )
    assert "reply to this email or call" in draft["body"]
    assert await auth.emails(DANA) == []
    # Moved before it was sent: the out-of-date draft goes, and the move has its own rule.
    await rule(demo, "appointment_changed", "send")
    await send(
        demo, "PATCH", f"appointments/{made['id']}", 200, starts_at=at(14, day=day).isoformat()
    )
    assert await demo.get("emails") == []
    [moved] = await auth.emails(DANA)
    assert moved["subject"] == "[MOCK] Your appointment with Bright Harbor Cleaning has a new time"
    assert f"is now on {at(14, day=day):%A, %B} {day.day} at 2:00 PM" in moved["text"]
    assert (moved["sender_name"], moved["reply_to"]) == (
        "Bright Harbor Cleaning",
        "hello@example.com",
    )
    # A title change is no move; cancelling is.
    await send(demo, "PATCH", f"appointments/{made['id']}", 200, notes="Gate code 0000")
    await send(demo, "POST", f"appointments/{made['id']}/cancel", 200)
    cancelled = (await auth.emails(DANA))[-1]
    assert cancelled["subject"].endswith("is cancelled") and len(await auth.emails(DANA)) == 2
    sent = await demo.get("emails?status=sent")
    assert [e["sent_by_rule"] for e in sent] == [True, True]
    assert "Gate code" not in str(sent)  # notes stay out of customers' emails
    # Only owners set rules; a member sees no email at all.
    await set_membership(line.database, demo, role="admin")
    refused(
        await demo.http.put(
            "emails/rules", json={"category": "appointment_reminder", "mode": "send"}
        ),
        403,
        "not_allowed",
    )
    assert len(await demo.get("emails?status=all")) == 3
    await set_membership(line.database, demo, role="member")
    refused(await demo.http.get("emails"), 403, "not_allowed")
    refused(await demo.http.get("emails/rules"), 403, "not_allowed")


async def test_a_declined_time_tells_the_caller(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    day = next_monday()
    use_model(
        auth,
        uses("hold_appointment", service="Standard home clean", start=f"Monday {day} 10:00"),
        says("Held."),
        summarised(owner_decisions=[]),
    )
    await call(line, number, "Book me Monday at ten.")
    [held] = await demo.get("appointments")
    await send(
        demo, "POST", f"customers/{held['customer_id']}/contacts", 201, kind="email", value=DANA
    )
    await rule(demo, "appointment_changed", "send")
    await rule(demo, "appointment_confirmed", "send")
    await send(demo, "POST", f"appointments/{held['id']}/decision", 200, decision="declined")
    [email] = await auth.emails(DANA)
    assert email["subject"] == "[MOCK] Bright Harbor Cleaning can't take that appointment"
    assert (
        "Sorry, Bright Harbor Cleaning can't take your Standard home clean appointment"
        in (email["text"])
    )


async def test_a_reminder_is_made_the_day_before_unless_the_time_changed(
    auth: Auth, line: Line, demo: Shop
) -> None:
    dana = await customer(demo)
    day = next_monday()
    await rule(demo, "appointment_reminder", "send")
    made = await book(demo, dana, day, 10)
    async with line.database.tenant_session(UUID(demo.id)) as session:
        [job] = (
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.kind == outbox.APPOINTMENT_REMINDER)
            )
        ).all()
    assert job.available_at == at(10, day=day) - timedelta(hours=24)
    assert await auth.emails(DANA) == []  # not yet its time
    start, tenant, appointment = at(10, day=day), UUID(demo.id), UUID(made["id"])
    await customer_emails.make_reminder(line.database, tenant, appointment, start)
    await customer_emails.make_reminder(line.database, tenant, appointment, start)  # run again
    [email] = await auth.emails(DANA)
    assert email["subject"] == "[MOCK] Reminder: your appointment with Bright Harbor Cleaning"
    assert f"is on {start:%A, %B} {day.day} at 10:00 AM" in email["text"]
    # Moved before its reminder: the old job finds another time and makes nothing.
    other = await book(demo, dana, day + timedelta(days=1), 10)
    old = at(10, day=day + timedelta(days=1))
    await send(
        demo,
        "PATCH",
        f"appointments/{other['id']}",
        200,
        starts_at=at(13, day=day + timedelta(days=1)).isoformat(),
    )
    await customer_emails.make_reminder(line.database, tenant, UUID(other["id"]), old)
    assert len(await auth.emails(DANA)) == 1
    await send(demo, "POST", f"appointments/{other['id']}/cancel", 200)
    # Moved after it was sent: the old job makes nothing; the new time gets its own job.
    await send(
        demo, "PATCH", f"appointments/{made['id']}", 200, starts_at=at(15, day=day).isoformat()
    )
    await customer_emails.make_reminder(line.database, tenant, appointment, start)
    async with line.database.tenant_session(tenant) as session:
        jobs = (
            await session.scalars(
                select(OutboxEvent.dedupe_key).where(
                    OutboxEvent.kind == outbox.APPOINTMENT_REMINDER
                )
            )
        ).all()
    assert len(jobs) == 4  # each appointment, at each of its times
    await send(demo, "POST", f"appointments/{made['id']}/cancel", 200)
    await customer_emails.make_reminder(line.database, tenant, appointment, at(15, day=day))
    assert len(await auth.emails(DANA)) == 1
    # Within a day of the start, no reminder is queued at all.
    soon = datetime.now(UTC) + timedelta(hours=5)
    await send(
        demo,
        "POST",
        "appointments",
        201,
        title="Key drop-off",
        minutes=15,
        customer_id=dana,
        starts_at=soon.isoformat(),
    )
    async with line.database.tenant_session(tenant) as session:
        count = len(
            (
                await session.scalars(
                    select(OutboxEvent.id).where(OutboxEvent.kind == outbox.APPOINTMENT_REMINDER)
                )
            ).all()
        )
    assert count == 4


async def test_too_many_automatic_emails_in_an_hour_wait_for_the_owner(
    auth: Auth, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(customer_emails, "AUTOMATIC_PER_HOUR", 2)
    dana = await customer(demo)
    day = next_monday()
    await rule(demo, "appointment_confirmed", "send")
    for hour in (8, 10, 12):
        await book(demo, dana, day, hour)
    assert len(await auth.emails(DANA)) == 2
    [held] = await demo.get("emails")
    assert "More than 2 automatic emails" in held["held_reason"]
    sent = await send(demo, "POST", f"emails/{held['id']}/send", 200)
    assert sent["held_reason"] is None and sent["sent_by_rule"] is False
    assert len(await auth.emails(DANA)) == 3


async def test_reminders_made_at_the_same_moment_share_the_limit(
    auth: Auth, line: Line, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(customer_emails, "AUTOMATIC_PER_HOUR", 2)
    dana = await customer(demo)
    day = next_monday()
    await rule(demo, "appointment_reminder", "send")
    booked = [await book(demo, dana, day, hour) for hour in (8, 10, 12, 14)]
    await asyncio.gather(
        *(
            customer_emails.make_reminder(
                line.database,
                UUID(demo.id),
                UUID(b["id"]),
                datetime.fromisoformat(b["starts_at"]),
            )
            for b in booked
        )
    )
    assert len(await auth.emails(DANA)) == 2
    held = await demo.get("emails")
    assert [bool(e["held_reason"]) for e in held if e["status"] == "draft"] == [True, True]


async def test_the_assistant_drafts_an_email_a_caller_asks_for(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(
        auth,
        uses(
            "draft_email",
            subject="Our cleaning checklist",
            body="Here is what a standard clean covers.",
            email="Dana.W@Example.org",
        ),
        says("The owner will check it and email you."),
        uses("draft_email", subject="Again", body="A second one.", email="dana.w@example.org"),
        says("Already drafted."),
        summarised(owner_decisions=[]),
    )
    await call(
        line, number, "Can you email me your checklist? It's dana.w@example.org", "And again?"
    )
    assert told(model, 0)["drafted"] is True and "Nothing is sent" in told(model, 0)["status"]
    assert told(model, 2)["drafted"] is False  # one a call
    [draft] = await demo.get("emails")
    assert (draft["category"], draft["to_email"], draft["address_from_caller"]) == (
        "assistant",
        "dana.w@example.org",
        True,
    )
    assert draft["call_id"] and draft["customer_id"]
    assert await auth.emails("dana.w@example.org") == []
    # Rules don't cover it, and the database refuses it queued without a person approving.
    async with line.database.tenant_session(UUID(demo.id)) as session:
        with pytest.raises(IntegrityError):
            await session.execute(update(EmailMessage).values(status="queued"))
    # Corrected by the owner, the address is theirs, and their approval sends it.
    edited = await send(demo, "PATCH", f"emails/{draft['id']}", 200, to_email="dana@example.org")
    assert edited["address_from_caller"] is False and edited["category"] == "assistant"
    await send(demo, "POST", f"emails/{draft['id']}/send", 200)
    [email] = await auth.emails("dana@example.org")
    assert email["subject"] == "[MOCK] Our cleaning checklist"
    logged = await audit(line, demo)
    assert [(a, actor) for a, actor, _ in logged] == [
        ("email.write", "assistant"),
        ("email.edit", "user"),
        ("email.approve", "user"),
    ]


async def test_the_assistant_drafts_nothing_without_an_address_or_in_a_test(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(
        auth,
        uses("draft_email", subject="Prices", body="Our prices."),
        uses("draft_email", subject="Prices", body="Our prices.", email="dana@example"),
        says("Could you spell your email address?"),
        summarised(owner_decisions=[]),
    )
    await call(line, number, "Email me your prices.")
    assert "no email address" in told(model, 0)["note"]
    assert "isn't a whole email address" in told(model, 1)["note"]
    chat = use_model(
        auth, uses("draft_email", subject="Hi", body="Hello", email="a@b.co"), says("Ok")
    )
    await ask(demo, await new_chat(demo), "Email me")
    assert "nothing was drafted" in told(chat, 0)["test_only"]
    assert await demo.get("emails?status=all") == []


async def test_drafting_emails_can_be_switched_off_but_never_let_through(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    allow = {"permissions": {"draft_email": "allow"}}
    assert (await demo.http.put("assistant/permissions", json=allow)).status_code == 422
    deny = {"permissions": {"draft_email": "deny"}}
    assert (await demo.http.put("assistant/permissions", json=deny)).status_code == 200
    model = use_model(
        auth,
        uses("draft_email", subject="Hi", body="Hello", email="a@b.co"),
        says("I'll pass that on."),
        summarised(owner_decisions=[]),
    )
    await call(line, number, "Email me.")
    first = model.requests[0]
    assert "draft_email" not in [t.name for t in first.tools]
    assert await demo.get("emails?status=all") == []


async def test_emails_stay_with_their_business_and_follow_a_merge(
    auth: Auth, line: Line, demo: Shop
) -> None:
    dana = await customer(demo)
    twin = await customer(demo, "Dana W.", email="dana.w@example.org")
    draft = await send(demo, "POST", "emails", 201, customer_id=twin, subject="Hi", body="Hello")
    other = await open_shop(auth)
    try:
        for method, path in (
            ("GET", f"emails/{draft['id']}"),
            ("PATCH", f"emails/{draft['id']}"),
            ("POST", f"emails/{draft['id']}/send"),
            ("POST", f"emails/{draft['id']}/discard"),
        ):
            body = {"body": "Mine now"} if method == "PATCH" else None
            refused(await other.http.request(method, path, json=body), 404, "not_found")
        assert await other.get("emails?status=all") == []
        refused(
            await other.http.post(
                "emails", json={"customer_id": dana, "subject": "H", "body": "B"}
            ),
            404,
            "not_found",
        )
    finally:
        await other.http.aclose()
    await send(demo, "POST", f"customers/{dana}/merge", 200, other_id=twin)
    [moved] = await demo.get(f"emails?customer_id={dana}")
    assert moved["id"] == draft["id"]
    async with line.database.tenant_session(UUID(demo.id)) as session:
        assert await session.scalar(text("SELECT count(*) FROM email_messages")) == 1
