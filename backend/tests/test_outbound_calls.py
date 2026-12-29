"""Calls to customers: none without their agreement, an allowed reason, the owner's yes and
calling hours. No test rings anyone: the provider here only counts."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError
from twilio.base.exceptions import TwilioRestException

from app.agents.purpose import TOOL as CHECK_TOOL
from app.agents.summaries import TOOL as SUMMARY_TOOL
from app.integrations.mock.billing import MockBilling
from app.integrations.ports import CallRefused, ModelReply
from app.integrations.twilio import calls as twilio_calls
from app.integrations.twilio.calls import TwilioCalls
from app.models import (
    ApprovalRequest,
    AuditEntry,
    Call,
    CallConsent,
    CustomerContact,
    Lead,
    Message,
    OutboundCall,
    OutboundRules,
    OutboxEvent,
    Subscription,
    Tenant,
    UsageEvent,
)
from app.services import call_consents, call_summaries, outbound_calls, outbox
from app.services.calls import CallerLine
from app.services.outbound_calls import next_time
from tests.browser import Auth
from tests.chat import failure, says, use_model, uses
from tests.demo import open_demo
from tests.phone import ACTION, DIAL, Line, Socket, give_number, new_number
from tests.shop import Shop, refused, set_membership
from tests.test_call_summaries import owner_of
from tests.test_documents import draft, send

DANA = "+13125550177"
ORIGIN = "https://app.example.com"
ANSWER = "/api/v1/webhooks/twilio/outbound/"
STATUS = "/api/v1/webhooks/twilio/outbound-status/"
OBJECTIVE = "Ask which day suits them for the spare key."


class Provider:
    """Stands where the phone company would: it only writes down what it was asked."""

    def __init__(self) -> None:
        self.asked: list[dict[str, str]] = []
        self.fails: Exception | None = None

    async def place_call(self, **asked: str) -> str:
        self.asked.append(asked)
        if self.fails:
            raise self.fails
        return "CA" + f"{len(self.asked):032x}"


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
def phones(auth: Auth, monkeypatch: pytest.MonkeyPatch) -> Provider:
    """Calls to customers switched on for the site."""
    provider = Provider()
    resources = auth.app.state.resources
    resources.outbound = True
    monkeypatch.setattr(resources.calls, "place_call", provider.place_call)
    monkeypatch.setattr(auth.worker, "_calls", resources.calls)
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))
    return provider


@pytest.fixture
async def demo(auth: Auth, phones: Provider) -> AsyncIterator[Shop]:
    shop = await open_demo(auth)
    yield shop
    await shop.http.aclose()


@pytest.fixture
async def own(line: Line, demo: Shop) -> str:
    number = new_number()
    await give_number(line.database, demo.id, number)
    return number


def checked(verdict: str = "service") -> ModelReply:
    return uses(CHECK_TOOL, verdict=verdict)


def summarised() -> ModelReply:
    return uses(
        SUMMARY_TOOL,
        caller_name="Someone Else",
        reason="A reminder.",
        summary="Dana was reached.",
        message="Friday is better for me.",
        answers=[],
        owner_decisions=[{"kind": "booking", "details": "Move it to Friday."}],
        urgent=False,
    )


async def dana(shop: Shop, *, agreed: bool = True, number: str = DANA, name: str = "Dana") -> str:
    made = await send(shop, "POST", "customers", 201, display_name=name, phone=number)
    if agreed:
        await agree(shop, number)
    return str(made["id"])


async def agree(shop: Shop, number: str = DANA, status: int = 204, **more: Any) -> Any:
    body = {
        "number": number,
        "how": "Signed the service form",
        "timezone": "America/Chicago",
        "confirmed": True,
    }
    return await send(shop, "POST", "outbound-calls/people/agreed", status, **(body | more))


async def invoice(shop: Shop, customer: str) -> dict[str, Any]:
    made = await draft(shop, "invoice", customer_id=customer)
    issued: dict[str, Any] = await send(shop, "POST", f"documents/{made['id']}/issue", 200)
    return issued


async def prepare(shop: Shop, customer: str, status: int = 201, **more: Any) -> Any:
    body = {"customer_id": customer, "number": DANA, "purpose": "other", "not_selling": True}
    return await send(shop, "POST", "outbound-calls", status, **(body | more))


async def reminder(shop: Shop, customer: str | None = None) -> dict[str, Any]:
    """A call about an unpaid invoice. No model is asked, as nothing was typed."""
    customer = customer or await dana(shop)
    bill = await invoice(shop, customer)
    made: dict[str, Any] = await prepare(shop, customer, purpose="invoice", document_id=bill["id"])
    return made


async def approve(shop: Shop, call: dict[str, Any], status: int = 200) -> Any:
    path = f"outbound-calls/{call['id']}/approve"
    return await send(shop, "POST", path, status, seen=call["seen"])


async def row(line: Line, shop: Shop, call: dict[str, Any]) -> OutboundCall:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        found = await session.get(OutboundCall, UUID(call["id"]))
        assert found
        return found


async def change(line: Line, shop: Shop, statement: Any) -> None:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(statement)


async def every(line: Line, shop: Shop, what: Any) -> list[Any]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        return list((await session.scalars(select(what))).all())


async def dial(
    line: Line, shop: Shop, call: dict[str, Any], *, at: datetime | None = None, on: bool = True
) -> OutboundCall:
    """The job, at the time the call is due whatever the time is here."""
    due = (await row(line, shop, call)).due_at
    await outbound_calls.dial(
        line.database,
        line.calls if on else None,
        ORIGIN,
        UUID(shop.id),
        UUID(call["id"]),
        plans_on=line.app.state.resources.billing is not None,
        now=at or due or datetime.now(UTC),
    )
    return await row(line, shop, call)


async def dialled(line: Line, shop: Shop) -> dict[str, Any]:
    call = await reminder(shop)
    await approve(shop, call)
    assert (await dial(line, shop, call)).status == "dialling"
    return call


def ours(line: Line, own: str, **more: str) -> dict[str, str]:
    """What Twilio sends about a call we made: the business is `From`."""
    return line.params(own) | {
        "From": own,
        "To": DANA,
        "Direction": "outbound-api",
        "CallSid": "CA" + f"{1:032x}",
        "CallStatus": "in-progress",
        **more,
    }


async def pick_up(line: Line, own: str, call: dict[str, Any], by: str = "human") -> str:
    response = await line.post(ours(line, own, AnsweredBy=by), path=ANSWER + call["id"])
    assert response.status_code == 200, response.text
    return response.text


async def talk(line: Line, own: str) -> Socket:
    return await line.call(
        own,
        changes={
            "callSid": "CA" + f"{1:032x}",
            "from": own,
            "to": DANA,
            "direction": "outbound-api",
            "customParameters": {"line": own},
        },
    )


async def hang_up(line: Line, own: str, call: dict[str, Any], **more: str) -> None:
    params = ours(line, own, CallStatus="completed", CallDuration="61", **more)
    assert (await line.post(params, path=STATUS + call["id"])).status_code == 204


async def work(auth: Auth) -> None:
    while await auth.worker.run_once():
        pass


# Agreement


async def test_nobody_is_called_without_a_record_that_they_agreed(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    customer = await dana(demo, agreed=False)
    bill = await invoice(demo, customer)
    body = {"purpose": "invoice", "document_id": bill["id"]}
    assert (await prepare(demo, customer, 409, **body))["code"] == "call_no_consent"
    await agree(demo)
    call = await prepare(demo, customer, **body)
    await approve(demo, call)
    # Taken off between the owner's yes and the call: dropped at once, and not dialled.
    await send(demo, "POST", "outbound-calls/people/remove", 204, number=DANA)
    assert (await dial(line, demo, call)).status == "cancelled"
    assert (await prepare(demo, customer, 409, **body))["code"] == "call_no_consent"
    assert phones.asked == []


async def test_the_check_at_dialling_does_not_trust_the_approval(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    await change(
        line,
        demo,
        update(CallConsent).values(status="ended", ended_at=datetime.now(UTC), ended_by="customer"),
    )
    found = await dial(line, demo, call)
    assert (found.status, found.reason, phones.asked) == ("stopped", "opted_out", [])


async def test_only_the_owner_can_add_someone_who_asked_to_stop(line: Line, demo: Shop) -> None:
    await dana(demo)
    async with calls_line(line, demo).open("member") as access:
        await call_consents.customer_stops(access, DANA)
    [person] = [p for p in await demo.get("outbound-calls/people?q=dana") if p["number"] == DANA]
    assert (person["state"], person["ended_at"] is None) == ("stopped", False)
    assert (await agree(demo, status=409))["code"] == "asked_to_stop"
    await set_membership(line.database, demo, role="admin")
    assert (await agree(demo, status=403, again=True))["code"] == "owner_only"
    await set_membership(line.database, demo, role="owner")
    await agree(demo, again=True)
    entries = [e for e in await every(line, demo, AuditEntry) if "call_consent" in e.action]
    assert [e.action for e in entries].count("call_consent.agreed") == 2
    assert all(DANA not in str(e.changes) for e in entries)


def calls_line(line: Line, shop: Shop) -> CallerLine:
    return CallerLine(line.database, UUID(shop.id))


async def test_agreement_needs_a_customers_us_number_and_a_confirmation(demo: Shop) -> None:
    assert (await agree(demo, "+13125550178", 422))["code"] == "not_a_customer"
    for number in ("+14165550123", "+18095550123", "+19005550123", "+442079460123"):
        assert (await agree(demo, number, 422))["code"] == "not_us", number
    await dana(demo, agreed=False)
    await agree(demo, status=422, confirmed=False)
    await agree(demo, status=422, how=" ")
    await agree(demo, status=422, timezone="Europe/London")


# Reasons


@pytest.mark.parametrize("verdict", ["selling", "harmful", "unclear"])
async def test_a_reason_that_sells_or_harms_is_refused(
    auth: Auth, line: Line, demo: Shop, own: str, verdict: str
) -> None:
    customer = await dana(demo)
    use_model(auth, checked(verdict))
    made = await prepare(demo, customer, 422, objective="Tell them about our spring special.")
    assert made["code"] == f"objective_{verdict}"
    assert await every(line, demo, OutboundCall) == []


async def test_a_reason_nobody_could_check_is_not_accepted(
    auth: Auth, line: Line, demo: Shop, own: str
) -> None:
    customer = await dana(demo)
    for reply in (failure("unavailable"), says("Looks fine."), uses(CHECK_TOOL, verdict="fine")):
        use_model(auth, reply)
        await prepare(demo, customer, 502, objective=OBJECTIVE)
    assert await every(line, demo, OutboundCall) == []


async def test_the_reason_is_data_to_the_checker_and_its_cost_is_counted(
    auth: Auth, line: Line, demo: Shop, own: str
) -> None:
    customer = await dana(demo)
    model = use_model(auth, uses(CHECK_TOOL, cost=40, verdict="service"), most=100)
    call = await prepare(demo, customer, purpose="information", objective=OBJECTIVE)
    assert (call["objective"], call["status"]) == (OBJECTIVE, "waiting")
    [request] = model.requests
    assert OBJECTIVE not in request.platform_rules + request.business_settings
    assert request.messages[0]["content"][0]["text"] == f"<reason>\n{OBJECTIVE}\n</reason>"
    [cost] = [u for u in await every(line, demo, UsageEvent) if u.source_type == "outbound_call"]
    assert cost.cost_micros == 40


async def test_each_reason_needs_what_it_is_about(demo: Shop, own: str) -> None:
    customer = await dana(demo)
    for purpose, code in (
        ("invoice", "invoice_needed"),
        ("appointment", "objective_needed"),
        ("information", "objective_needed"),
        ("other", "objective_needed"),
    ):
        assert (await prepare(demo, customer, 422, purpose=purpose))["code"] == code
    await prepare(demo, customer, 422, purpose="marketing", objective=OBJECTIVE)
    bill = await invoice(demo, customer)
    body = {"purpose": "invoice", "document_id": bill["id"]}
    await prepare(demo, customer, 422, **body, not_selling=False)
    # Another customer's invoice.
    other = await dana(demo, number="+13125550178", name="Lee")
    theirs = await prepare(demo, other, 409, **body, number="+13125550178")
    assert theirs["code"] == "call_invoice_settled"


async def test_a_paid_invoice_is_not_chased(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    [bill] = [d for d in await demo.get("documents") if d["kind"] == "invoice"]
    await send(demo, "POST", f"documents/{bill['id']}/close", 200, outcome="void")
    found = await dial(line, demo, call)
    assert (found.status, found.reason, phones.asked) == ("stopped", "invoice_settled", [])


# The owner's yes


async def test_nothing_is_dialled_until_the_owner_says_yes(
    auth: Auth, line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    assert (call["status"], call["due_at"], call["problem"]) == ("waiting", None, None)
    assert "Am I speaking with Dana?" in call["opening"] and "press 9" in call["opening"]
    await work(auth)
    assert (await dial(line, demo, call, at=datetime.now(UTC))).status == "waiting"
    assert phones.asked == []
    assert (await demo.get("dashboard/summary"))["briefing"]["calls_to_approve"] == 1
    for role in ("admin", "member"):
        await set_membership(line.database, demo, role=role)
        refused(
            await demo.http.post(
                f"outbound-calls/{call['id']}/approve", json={"seen": call["seen"]}
            ),
            403,
            "not_allowed",
        )
    await set_membership(line.database, demo, role="owner")
    approved = await approve(demo, call)
    assert (approved["status"], approved["due_at"] is None) == ("approved", False)
    assert (await approve(demo, call, 409))["code"] == "already_decided"


async def test_what_is_approved_is_what_was_seen(demo: Shop, own: str) -> None:
    call = await reminder(demo)
    path = f"customers/{call['customer_id']}"
    changed = await demo.http.patch(path, json={"display_name": "Dana Reyes"})
    assert changed.status_code == 200, changed.text
    assert (await approve(demo, call, 409))["code"] == "call_changed"


async def test_a_cancelled_call_is_not_made(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    await send(demo, "POST", f"outbound-calls/{call['id']}/cancel", 204)
    assert (await dial(line, demo, call)).status == "cancelled"
    assert phones.asked == []


async def test_an_old_approval_lapses(line: Line, demo: Shop, own: str, phones: Provider) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    long_ago = datetime.now(UTC) - timedelta(days=6)
    await change(line, demo, update(OutboundCall).values(approved_at=long_ago))
    found = await dial(line, demo, call)
    assert (found.reason, phones.asked) == ("expired", [])


# Calling hours


def chicago(day: int, hour: int, minute: int = 0) -> datetime:
    """January 2027: the 4th is a Monday."""
    return datetime(2027, 1, day, hour, minute, tzinfo=ZoneInfo("America/Chicago"))


@pytest.mark.parametrize(
    ("now", "zone", "then"),
    [
        (chicago(4, 9), "America/Chicago", chicago(4, 9)),
        (chicago(4, 17, 59), "America/Chicago", chicago(4, 17, 59)),
        (chicago(4, 18), "America/Chicago", chicago(5, 9)),
        (chicago(4, 8, 59), "America/Chicago", chicago(4, 9)),
        (chicago(8, 18), "America/Chicago", chicago(11, 9)),  # Friday evening
        (chicago(9, 12), "America/Chicago", chicago(11, 9)),  # Saturday
        # Theirs, not the business's: 9 AM in Chicago is 7 AM in Los Angeles.
        (chicago(4, 9), "America/Los_Angeles", chicago(4, 11)),
        (chicago(4, 17, 30), "America/New_York", chicago(5, 8)),
    ],
)
def test_calls_wait_for_the_customers_own_hours(now: datetime, zone: str, then: datetime) -> None:
    allowed = OutboundRules(starts_at=time(9), ends_at=time(18), weekends=False, daily_most=10)
    assert next_time(allowed, zone, now) == then


async def test_a_job_that_runs_outside_the_hours_moves_the_call(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    late = datetime.now(ZoneInfo("America/Chicago")).replace(hour=23) + timedelta(days=1)
    await change(line, demo, update(OutboundCall).values(due_at=late))
    found = await dial(line, demo, call, at=late)
    assert (found.status, phones.asked) == ("approved", [])
    assert found.due_at and found.due_at.astimezone(ZoneInfo("America/Chicago")).hour == 9
    jobs = [e for e in await every(line, demo, OutboxEvent) if e.kind == "outbound_call"]
    assert found.due_at in [j.available_at for j in jobs]


async def test_hours_can_only_be_narrowed(line: Line, demo: Shop) -> None:
    body = {"starts_at": "10:00", "ends_at": "16:00", "weekends": True, "daily_most": 3}
    await send(demo, "PUT", "outbound-calls/rules", 200, **body)
    assert (await demo.get("outbound-calls"))["rules"]["daily_most"] == 3
    for wrong in ({"starts_at": "07:59"}, {"ends_at": "20:01"}, {"daily_most": 51}):
        await send(demo, "PUT", "outbound-calls/rules", 422, **(body | wrong))
    await send(demo, "PUT", "outbound-calls/rules", 422, **(body | {"ends_at": "09:00"}))
    with pytest.raises(IntegrityError):
        await change(line, demo, update(OutboundRules).values(starts_at=time(7)))
    await set_membership(line.database, demo, role="admin")
    await send(demo, "PUT", "outbound-calls/rules", 403, **body)


# How often, and at most once


async def test_a_number_is_not_called_again_too_soon(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    first = await dialled(line, demo)
    again = await reminder(demo, first["customer_id"])
    assert "in the last day" in again["problem"]
    assert (await approve(demo, again, 409))["code"] == "call_called_recently"
    three_days = datetime.now(UTC) - timedelta(days=3)
    await change(
        line,
        demo,
        update(OutboundCall)
        .where(OutboundCall.id == UUID(first["id"]))
        .values(dialled_at=three_days),
    )
    made = await row(line, demo, first)
    for _ in range(2):
        await change(
            line,
            demo,
            insert(OutboundCall).values(
                tenant_id=made.tenant_id,
                customer_id=made.customer_id,
                number=DANA,
                purpose="invoice",
                document_id=made.document_id,
                status="missed",
                approved_by=made.approved_by,
                approved_at=three_days,
                due_at=three_days,
                dialled_at=three_days,
            ),
        )
    assert (await approve(demo, again, 409))["code"] == "call_called_enough"


async def test_the_days_limit_holds_when_calls_are_dialled_together(
    line: Line, demo: Shop, own: str, phones: Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted = outbound_calls._too_often

    async def slowly(access: Any, number: str) -> str | None:
        found = await counted(access, number)
        await asyncio.sleep(0.2)  # time enough for the others to count too
        return found

    body = {"starts_at": "09:00", "ends_at": "18:00", "weekends": False, "daily_most": 1}
    await send(demo, "PUT", "outbound-calls/rules", 200, **body)
    calls = []
    for number in (DANA, "+13125550178", "+13125550179"):
        customer = await dana(demo, number=number, name=f"Customer {number[-1]}")
        bill = await invoice(demo, customer)
        call = await prepare(
            demo, customer, purpose="invoice", document_id=bill["id"], number=number
        )
        await approve(demo, call)
        calls.append(call)
    monkeypatch.setattr(outbound_calls, "_too_often", slowly)
    found = await asyncio.gather(*(dial(line, demo, c) for c in calls))
    assert len(phones.asked) == 1
    assert sorted(str(f.reason) for f in found) == ["None", "day_full", "day_full"]


async def test_a_call_is_dialled_once_whatever_happens(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    phones.fails = TimeoutError()  # it may be ringing all the same
    await asyncio.gather(*(dial(line, demo, call) for _ in range(3)))
    found = await dial(line, demo, call)
    assert (found.status, len(phones.asked)) == ("dialling", 1)
    await change(
        line,
        demo,
        update(OutboundCall).values(dialled_at=datetime.now(UTC) - timedelta(hours=1)),
    )
    [listed] = (await demo.get("outbound-calls"))["calls"]
    assert listed["unheard"] is True


async def test_a_refused_call_is_shown_as_failed(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    phones.fails = CallRefused()
    found = await dial(line, demo, call)
    assert (found.status, found.reason) == ("failed", "refused")


async def test_the_worker_makes_an_approved_call_when_it_is_due(
    auth: Auth,
    demo: Shop,
    own: str,
    phones: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(outbound_calls, "next_time", lambda rules, zone, now: now)
    call = await reminder(demo)
    await approve(demo, call)
    await work(auth)
    [asked] = phones.asked
    assert (asked["to"], asked["line"]) == (DANA, own)
    assert asked["answer_url"].endswith(ANSWER + call["id"])
    assert asked["status_url"].endswith(STATUS + call["id"])


# The site, the plan and the business


async def test_switched_off_it_calls_nobody(
    auth: Auth, line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    auth.app.state.resources.outbound = False
    found = await demo.get("outbound-calls")
    assert found["available"] is False
    plans = (await line.http.get("/api/v1/site")).json()["plans"]
    assert not any(p["outbound_calls"] for p in plans)
    stopped = await dial(line, demo, call, on=False)
    assert (stopped.reason, phones.asked) == ("off", [])
    assert (
        await prepare(
            demo, call["customer_id"], 409, purpose="invoice", document_id=str(stopped.document_id)
        )
    )["code"] == "call_off"


async def test_only_premier_has_it(
    auth: Auth, line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    call = await reminder(demo)
    await approve(demo, call)
    auth.app.state.resources.billing = MockBilling()
    model = use_model(auth)
    await change(
        line,
        demo,
        insert(Subscription).values(
            tenant_id=UUID(demo.id), plan_key="executive", started_at=datetime.now(UTC)
        ),
    )
    found = await demo.get("outbound-calls")
    assert (found["included"], found["plans"]) == (False, ["Premier"])
    # Claude isn't asked for a plan that can't call.
    refusal = await prepare(demo, call["customer_id"], 402, objective=OBJECTIVE)
    assert (refusal["code"], model.requests) == ("call_plan", [])
    assert (await dial(line, demo, call)).reason == "plan"
    await change(line, demo, update(Subscription).values(plan_key="premier"))
    assert (await demo.get("outbound-calls"))["included"] is True
    assert phones.asked == []


async def test_a_closed_business_a_moved_number_or_no_line_stops_a_call(
    line: Line, demo: Shop, own: str, phones: Provider
) -> None:
    for statement, reason in (
        (update(Tenant).values(status="suspended", suspended_at=func.now()), "closed"),
        (
            update(CustomerContact)
            .values(value="+13125550111")
            .where(CustomerContact.value == DANA),
            "number_moved",
        ),
    ):
        customer = None
        existing = [c for c in await demo.get("customers") if DANA in str(c)]
        if existing:
            customer = existing[0]["id"]
        call = await reminder(demo, customer)
        await approve(demo, call)
        await change(line, demo, statement)
        found = await dial(line, demo, call)
        assert found.reason == reason
        await change(line, demo, update(Tenant).values(status="active", suspended_at=None))
    assert phones.asked == []


async def test_without_a_number_of_its_own_nothing_can_be_prepared(demo: Shop) -> None:
    customer = await dana(demo)
    bill = await invoice(demo, customer)
    made = await prepare(demo, customer, 409, purpose="invoice", document_id=bill["id"])
    assert made["code"] == "call_no_line"


# The call itself


async def test_the_reason_is_given_only_to_the_customer(
    auth: Auth, line: Line, demo: Shop, own: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[Any] = []  # what automations and Zapier would hear of

    async def happened(*what: Any, **_: Any) -> None:
        told.append(what[2])

    monkeypatch.setattr(call_summaries, "happened", happened)
    call = await dialled(line, demo)
    twiml = await pick_up(line, own, call)
    assert "an AI" in twiml and "Am I speaking with Dana?" in twiml and "press 9" in twiml
    assert "nvoice" not in twiml and 'dtmfDetection="true"' in twiml
    assert f'<Parameter name="line" value="{own}"' in twiml
    model = use_model(
        auth,
        uses("get_call_details", speaking_with_customer=False),
        says("Is Dana there?"),
        uses("get_call_details", speaking_with_customer=True),
        says("It is about an unpaid invoice."),
        summarised(),
    )
    socket = await talk(line, own)
    await socket.send(type="prompt", voicePrompt="Who is this?", lang="en-US", last=True)
    assert await socket.reply() == "Is Dana there?"
    before = str(model.requests[0]) + str(model.requests[1])
    assert "reason_for_this_call" in model.requests[0].business_settings
    assert "Dana" not in model.requests[0].platform_rules + model.requests[0].business_settings
    assert "Invoice INV" not in before
    await socket.send(type="prompt", voicePrompt="This is Dana.", lang="en-US", last=True)
    assert "unpaid" in await socket.reply()
    assert "Invoice INV" in str(model.last_result) or "Invoice" in str(model.requests[3].messages)
    await socket.hang_up()
    await hang_up(line, own, call)

    found = await row(line, demo, call)
    assert (found.status, found.call_id is None) == ("done", False)
    [listed] = await demo.get("calls")
    assert (listed["direction"], listed["from_number"]) == ("outbound", DANA)
    emails = [e for e in await auth.emails(await owner_of(line, demo)) if "Call to" in e["subject"]]
    assert [e["subject"] for e in emails] == ["[MOCK] Call to Dana"]
    assert "called Dana, as approved" in emails[0]["text"]
    assert len(await every(line, demo, ApprovalRequest)) == 1  # the owner still decides
    # Nobody called the business, and it has known Dana all along.
    assert await every(line, demo, Lead) == []
    assert told == []
    assert (await demo.get("dashboard/summary"))["briefing"]["calls"] == 0


async def test_pressing_9_stops_all_calls_without_the_model(
    auth: Auth, line: Line, demo: Shop, own: str
) -> None:
    call = await dialled(line, demo)
    await pick_up(line, own, call)
    model = use_model(auth)
    socket = await talk(line, own)
    waiting = await reminder(demo, call["customer_id"])
    await socket.send(type="dtmf", digit="9")
    assert "won't get any more calls" in await socket.reply()
    assert (await socket.receive())["type"] == "end"
    assert model.requests == []
    [person] = [p for p in await demo.get("outbound-calls/people") if p["number"] == DANA]
    assert person["state"] == "stopped"
    found = await row(line, demo, waiting)
    assert (found.status, found.reason) == ("cancelled", "opted_out")
    assert any("pressed 9" in str(m.content) for m in await every(line, demo, Message))


async def test_saying_stop_calling_works_through_the_model_and_without_it(
    auth: Auth, line: Line, demo: Shop, own: str
) -> None:
    call = await dialled(line, demo)
    await pick_up(line, own, call)
    model = use_model(auth, uses("stop_calls"), says("Done. Goodbye."), failure("unavailable"))
    socket = await talk(line, own)
    await socket.send(type="prompt", voicePrompt="Don't ring me.", lang="en-US", last=True)
    await socket.reply()
    assert model.last_result["is_error"] is False if "is_error" in model.last_result else True
    [consent] = await every(line, demo, CallConsent)
    assert (consent.status, consent.ended_by) == ("ended", "customer")
    await agree(demo, again=True)
    await socket.send(type="prompt", voicePrompt="Hello?", lang="en-US", last=True)
    await socket.reply()  # Claude is down: the script takes over
    await socket.send(type="prompt", voicePrompt="Please stop calling me", lang="en-US", last=True)
    assert "won't get any more calls" in await socket.reply()
    [consent] = await every(line, demo, CallConsent)
    assert consent.status == "ended"


async def test_a_caller_can_ask_for_no_calls_but_not_for_the_details(
    auth: Auth, line: Line, demo: Shop, own: str
) -> None:
    async def tools() -> set[str]:
        model = use_model(auth, uses("get_call_details", speaking_with_customer=True), says("Hi."))
        socket = await line.call(own)
        await socket.send(type="prompt", voicePrompt="Hello", lang="en-US", last=True)
        await socket.reply()
        await socket.hang_up()
        assert model.last_result["is_error"] is True
        return {t.name for t in model.requests[0].tools}

    assert "stop_calls" not in await tools()  # it has never called anyone
    await dana(demo)
    found = await tools()
    assert "stop_calls" in found and "get_call_details" not in found


@pytest.mark.parametrize("by", ["machine_end_beep", "machine_end_silence", "machine_start"])
async def test_a_voicemail_hears_no_private_matter(
    line: Line, demo: Shop, own: str, by: str
) -> None:
    call = await dialled(line, demo)
    twiml = await pick_up(line, own, call, by)
    assert "<Say" in twiml and "<Hangup" in twiml and "<Connect" not in twiml
    assert "Dana" not in twiml and "nvoice" not in twiml
    assert " ".join(own.removeprefix("+1")) in twiml
    assert await pick_up(line, own, call, by) == twiml  # asked again
    await hang_up(line, own, call)
    found = await row(line, demo, call)
    assert (found.status, found.reason) == ("missed", "voicemail")
    assert await every(line, demo, Call) == []


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("busy", ("missed", "busy")),
        ("no-answer", ("missed", "no_answer")),
        ("failed", ("failed", "unreachable")),
        ("completed", ("missed", "no_answer")),
    ],
)
async def test_an_unanswered_call_says_so(
    line: Line, demo: Shop, own: str, status: str, expected: tuple[str, str]
) -> None:
    call = await dialled(line, demo)
    params = ours(line, own, CallStatus=status)
    assert (await line.post(params, path=STATUS + call["id"])).status_code == 204
    found = await row(line, demo, call)
    assert (found.status, found.reason) == expected


async def test_answers_that_are_not_ours_are_hung_up_on(
    auth: Auth, line: Line, demo: Shop, own: str
) -> None:
    call = await dialled(line, demo)
    path = ANSWER + call["id"]
    assert (await line.post(ours(line, own), "wrong", path=path)).status_code == 403
    other = await open_demo(auth)
    theirs = new_number()
    await give_number(line.database, other.id, theirs)
    await dana(demo, number="+13125550188", name="Lee")  # agreed too, but isn't who was called
    for params, where in (
        (ours(line, theirs), path),  # another business's line
        (ours(line, own, To="+13125550188"), path),
        (ours(line, own, CallSid="CA" + "f" * 32), path),
        (ours(line, own, Direction="inbound"), path),
        (ours(line, own), ANSWER + str(uuid4())),
    ):
        response = await line.post(params, path=where)
        assert "<Hangup" in response.text and "<Connect" not in response.text
    # They stopped the calls while the phone was ringing.
    async with calls_line(line, demo).open("member") as access:
        await call_consents.customer_stops(access, DANA)
    assert "<Hangup" in await pick_up(line, own, call)
    await other.http.aclose()


async def test_the_owner_is_rung_from_the_businesses_number(
    auth: Auth, line: Line, demo: Shop, own: str
) -> None:
    call = await dialled(line, demo)
    await pick_up(line, own, call)
    use_model(auth, says("Hello."))
    socket = await talk(line, own)
    await socket.send(type="prompt", voicePrompt="Hi", lang="en-US", last=True)
    await socket.reply()
    await socket.hang_up()
    # The conversation ends, and Twilio asks what is next.
    params = ours(line, own, SessionStatus="completed", SessionDuration="20")
    ended = await line.post(params, path=ACTION)
    assert ended.status_code == 200
    [record] = await every(line, demo, Call)
    assert (record.ended_at is None, record.duration_seconds) == (False, 20)
    dropped = await line.post(ours(line, own, DialCallStatus="no-answer"), path=DIAL)
    assert dropped.status_code == 200


# Keeping apart


async def test_each_business_sees_only_its_own(auth: Auth, demo: Shop, own: str) -> None:
    call = await reminder(demo)
    other = await open_demo(auth)
    assert (await other.get("outbound-calls"))["calls"] == []
    path = f"outbound-calls/{call['id']}"
    refused(await other.http.post(path + "/cancel"), 404, "not_found")
    refused(await other.http.post(path + "/approve", json={"seen": call["seen"]}), 404, "not_found")
    refused(
        await other.http.post("outbound-calls/people/remove", json={"number": DANA}),
        404,
        "not_found",
    )
    assert await other.get(f"outbound-calls/subjects?customer_id={call['customer_id']}") == []
    await other.http.aclose()


async def test_members_cannot_prepare_calls(line: Line, demo: Shop) -> None:
    await set_membership(line.database, demo, role="member")
    for path in ("outbound-calls", "outbound-calls/people"):
        refused(await demo.http.get(path), 403, "not_allowed")


async def test_the_site_never_dials_through_the_practice_line() -> None:
    placed = await TwilioCalls.mock().place_call(
        to=DANA, line="+13125550100", answer_url=ORIGIN, status_url=ORIGIN
    )
    assert placed == "CA-MOCK"


class Rest:
    """Stands in for Twilio's client."""

    def __init__(self, status: int | None = None) -> None:
        self.status, self.asked = status, list[dict[str, Any]]()
        self.calls = self

    def __call__(self, *_: str) -> "Rest":
        return self

    def create(self, **asked: Any) -> Any:
        self.asked.append(asked)
        if self.status:
            raise TwilioRestException(self.status, "Calls", "No")
        return type("Placed", (), {"sid": "CA" + "2" * 32})


async def test_what_twilio_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = TwilioCalls("AC" + "3" * 32, "token")
    where = {"to": DANA, "line": "+13125550100", "answer_url": "a", "status_url": "s"}
    rest = Rest()
    monkeypatch.setattr(twilio_calls, "Client", rest)
    assert await provider.place_call(**where) == "CA" + "2" * 32
    [asked] = rest.asked
    assert (asked["to"], asked["from_"], asked["url"]) == (DANA, "+13125550100", "a")
    assert asked["machine_detection"] == "DetectMessageEnd"
    assert asked["time_limit"] == 600
    assert "record" not in asked
    monkeypatch.setattr(twilio_calls, "Client", Rest(400))
    with pytest.raises(CallRefused):
        await provider.place_call(**where)
    monkeypatch.setattr(twilio_calls, "Client", Rest(503))
    with pytest.raises(TwilioRestException):
        await provider.place_call(**where)
