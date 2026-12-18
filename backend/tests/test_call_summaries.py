"""Every finished call gets one summary and one email to the owner, whatever goes wrong."""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.agents.instructions import PHONE_RULES
from app.agents.summaries import SUMMARY_RULES, TOOL
from app.integrations.mock.model import MockModel
from app.integrations.ports import ModelReply
from app.models import ApprovalRequest, Call, CallSummary, Customer, Membership, User
from app.services import outbox
from app.services.call_summaries import GIVE_UP_AFTER, email_owner
from tests.browser import Auth
from tests.chat import failure, says, use_model, uses
from tests.demo import open_demo
from tests.phone import ACTION, Line, give_number, new_number
from tests.shop import Shop

CALLER = "+13125550177"
SUMMARY: dict[str, Any] = {
    "caller_name": "Dana Reyes",
    "reason": "A deep clean next Friday.",
    "summary": "Dana asked the deep clean price and was told $220. She wants next Friday.",
    "message": "Please call me back to confirm Friday morning.",
    "answers": [{"question": "Do you have pets?", "answer": "One cat."}],
    "owner_decisions": [{"kind": "booking", "details": "Deep clean, next Friday morning."}],
    "urgent": False,
}


def summarised(**changes: Any) -> ModelReply:
    return uses(TOOL, stop="tool_use", **(SUMMARY | changes))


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


async def call_emails(auth: Auth, line: Line, shop: Shop) -> list[dict[str, str]]:
    """Runs the waiting jobs, then the call emails this business's owner has."""
    emails = await auth.emails(await owner_of(line, shop))
    return [email for email in emails if "Call from" in email["subject"]]


async def owner_of(line: Line, shop: Shop) -> str:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        email: str | None = await session.scalar(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.role == "owner")
        )
    assert email
    return email


async def call(line: Line, number: str, *said: str, status: str = "completed") -> str:
    """A whole call: ring, say each thing and hear the reply, hang up, and the end report."""
    params = line.params(number, From=CALLER)
    assert (await line.post(params)).status_code == 200
    if said:
        socket = await line.call(number, changes={"callSid": params["CallSid"]})
        for words in said:
            await socket.send(type="prompt", voicePrompt=words, lang="en-US", last=True)
            await socket.reply()
        await socket.hang_up()
    ended = line.params(number, CallSid=params["CallSid"], SessionStatus=status)
    ended |= {"SessionDuration": "95"}
    assert (await line.post(ended, path=ACTION)).status_code == 200
    return params["CallSid"]


async def record(line: Line, shop: Shop, model: Any, **where: Any) -> list[Any]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        return list((await session.scalars(select(model).filter_by(**where))).all())


async def test_a_finished_call_is_summarised_and_the_owner_emailed_once(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(
        auth, says("A deep clean is $220."), says("I'll pass that to the owner."), summarised()
    )
    await call(line, number, "How much is a deep clean?", "Book me for Friday. I'm Dana.")
    emails = await call_emails(auth, line, demo)

    [summary] = await record(line, demo, CallSummary)
    assert (summary.source, summary.caller_name) == ("mock", "Dana Reyes")
    assert summary.message == SUMMARY["message"]
    [approval] = await record(line, demo, ApprovalRequest)
    assert (approval.kind, approval.status) == ("booking", "pending")
    [customer] = await record(line, demo, Customer)
    assert customer.display_name == "Dana Reyes" and approval.customer_id == customer.id
    [call_record] = await record(line, demo, Call)
    assert call_record.owner_notified_at is not None

    [email] = emails
    assert email["subject"] == "[MOCK] Call from Dana Reyes"
    for part in (CALLER, "1 min 35 s", SUMMARY["summary"], SUMMARY["message"], "One cat."):
        assert part in email["text"]
    assert "Booking: Deep clean, next Friday morning." in email["text"]
    assert "the assistant promised nothing" in email["text"]

    # What the caller said is data in the message, never part of the instructions.
    request = model.requests[-1]
    assert request.platform_rules == SUMMARY_RULES
    assert "Book me for Friday" not in request.business_settings
    transcript = request.messages[0]["content"][0]["text"]
    assert transcript.startswith("<transcript>\nCaller: How much is a deep clean?\nAssistant:")
    assert "Do you have pets?" not in transcript  # the owner's questions come from settings
    assert [tool.name for tool in request.tools] == [TOOL]


async def test_repeats_change_nothing(auth: Auth, line: Line, demo: Shop, number: str) -> None:
    use_model(auth, says("Hello."), summarised())
    sid = await call(line, number, "Hi")
    # Twilio sends the end report again, and the jobs run again.
    again = line.params(number, CallSid=sid, SessionStatus="completed")
    assert (await line.post(again, path=ACTION)).status_code == 200
    assert len(await call_emails(auth, line, demo)) == 1
    # The call is marked, so even a mailer without the provider's duplicate check sends nothing.
    sent: list[str] = []
    await email_owner(line.database, Counting(sent), "", UUID(demo.id), await call_id(line, demo))
    assert sent == []
    assert len(await record(line, demo, CallSummary)) == 1
    assert len(await record(line, demo, ApprovalRequest)) == 1


class Counting:
    def __init__(self, sent: list[str]) -> None:
        self.sent = sent

    async def send(self, *, to: str, subject: str, text: str, **extra: Any) -> None:
        self.sent.append(to)


async def call_id(line: Line, shop: Shop) -> UUID:
    [found] = await record(line, shop, Call)
    identifier: UUID = found.id
    return identifier


async def test_an_email_whose_mark_was_lost_is_not_sent_twice(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    """The provider sent it, but the worker stopped before recording that. The key prevents a
    second copy."""
    use_model(auth, says("Hello."), summarised())
    await call(line, number, "Hi")
    assert len(await call_emails(auth, line, demo)) == 1
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(Call).values(owner_notified_at=None))
    await email_owner(
        line.database, auth.worker._mailer, "", UUID(demo.id), await call_id(line, demo)
    )
    assert len(await call_emails(auth, line, demo)) == 1


async def test_a_caller_who_said_nothing_gets_a_record_but_no_email_by_default(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(auth)  # Claude is not asked
    assert (await demo.get("business-profile"))["email_silent_calls"] is False
    await call(line, number)
    assert await call_emails(auth, line, demo) == []
    [summary] = await record(line, demo, CallSummary)
    assert summary.source == "silent" and model.requests == []
    [listed] = await demo.get("calls")
    assert listed["summary"]["summary"] == "The caller hung up before saying anything."
    # A caller who did speak is still emailed.
    use_model(auth, says("Hello."), summarised())
    await call(line, number, "Hi")
    assert len(await call_emails(auth, line, demo)) == 1


async def test_the_owner_can_ask_to_hear_about_silent_calls(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    response = await demo.save(email_silent_calls=True)
    assert response.status_code == 200, response.text
    use_model(auth)
    await call(line, number)
    [email] = await call_emails(auth, line, demo)
    assert "hung up before saying anything" in email["text"]
    assert email["subject"] == f"[MOCK] Call from {CALLER}"


async def test_a_failed_summary_is_retried(
    auth: Auth, line: Line, demo: Shop, number: str, owner: AsyncConnection
) -> None:
    use_model(auth, says("Hello."), failure("busy"), summarised(urgent=True))
    await call(line, number, "Hi")
    await run_all(auth, owner)
    [summary] = await record(line, demo, CallSummary)
    assert summary.source == "mock" and summary.urgent
    [email] = await call_emails(auth, line, demo)
    assert email["subject"].startswith("[MOCK] URGENT: Call from")


async def test_an_unusable_summary_is_retried(
    auth: Auth, line: Line, demo: Shop, number: str, owner: AsyncConnection
) -> None:
    use_model(
        auth,
        says("Hello."),
        summarised(owner_decisions=[{"kind": "free", "details": "x"}]),
        says("I wrote text instead of the record."),
        summarised(),
    )
    await call(line, number, "Hi")
    await run_all(auth, owner)
    [summary] = await record(line, demo, CallSummary)
    assert summary.source == "mock" and summary.caller_name == "Dana Reyes"


async def test_the_owner_hears_about_the_call_even_if_claude_keeps_failing(
    auth: Auth, line: Line, demo: Shop, number: str, owner: AsyncConnection
) -> None:
    use_model(auth, says("Hello."), *[failure("unavailable")] * GIVE_UP_AFTER)
    await call(line, number, "Hi", status="failed")
    await run_all(auth, owner)
    [summary] = await record(line, demo, CallSummary)
    assert summary.source == "unavailable"
    [email] = await call_emails(auth, line, demo)
    assert "could not be summarised" in email["text"]
    assert "ended early because of a technical problem" in email["text"]


async def test_the_spending_limit_gives_a_plain_record_at_once(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(auth, says("Hello."), most=0)
    await call(line, number, "Hi")
    model.most = 10**12  # more than any day's limit
    [email] = await call_emails(auth, line, demo)
    assert "could not be summarised" in email["text"]
    assert len(model.requests) == 1  # only the call; the summary was never asked for


async def test_a_name_the_customer_has_is_kept(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    use_model(auth, says("Hello."), summarised(), says("Hello."), summarised(caller_name="Bob"))
    await call(line, number, "Hi")
    await auth.emails("nobody")
    await call(line, number, "Hi")
    await auth.emails("nobody")
    [customer] = await record(line, demo, Customer)
    assert customer.display_name == "Dana Reyes"
    assert sorted(s.caller_name for s in await record(line, demo, CallSummary)) == [
        "Bob",
        "Dana Reyes",
    ]


async def test_only_this_businesss_owner_is_told(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    other = await open_demo(auth)
    use_model(auth, says("Hello."), summarised())
    await call(line, number, "Hi")
    assert len(await call_emails(auth, line, demo)) == 1
    assert await call_emails(auth, line, other) == []
    assert await record(line, other, CallSummary) == []


def test_calls_are_told_to_take_messages_and_promise_nothing() -> None:
    assert "offer to take a message" in PHONE_RULES
    assert "Never agree to a booking" in PHONE_RULES


async def run_all(auth: Auth, owner: AsyncConnection) -> None:
    """Run every job until none is left, without waiting for retries."""
    for _ in range(20):
        await auth.emails("nobody")
        await owner.execute(
            text("UPDATE outbox_events SET available_at = now() WHERE status = 'pending'")
        )
        await owner.commit()


async def test_the_practice_model_writes_a_labelled_summary(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    auth.app.state.resources.model = MockModel(word_delay=0)
    await call(line, number, "Do you clean ovens?")
    [email] = await call_emails(auth, line, demo)
    [summary] = await record(line, demo, CallSummary)
    assert summary.source == "mock"
    assert summary.summary.startswith("[MOCK] Practice summary, not Claude.")
    assert '"Do you clean ovens?"' in summary.summary
    assert "made by the practice model, not Claude" in email["text"]
