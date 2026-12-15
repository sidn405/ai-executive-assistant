"""Call history, customers and decisions in the dashboard."""

from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, update

from app.models import AuditEntry, Call
from app.services import outbox
from tests.browser import Auth
from tests.chat import says, use_model
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, refused, set_membership
from tests.test_call_summaries import CALLER, SUMMARY, call, summarised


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


async def a_summarised_call(auth: Auth, line: Line, number: str) -> None:
    use_model(auth, says("A deep clean is $220."), summarised())
    await call(line, number, "How much is a deep clean?")
    await auth.emails("nobody@example.com")  # runs the summary job


async def test_a_call_shows_with_its_summary_transcript_and_decisions(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    await a_summarised_call(auth, line, number)
    [item] = await demo.get("calls")
    assert (item["from_number"], item["customer_name"], item["status"]) == (
        CALLER,
        "Dana Reyes",
        "completed",
    )
    assert item["summary"]["summary"] == SUMMARY["summary"] and item["summary"]["source"] == "mock"
    assert item["summary"]["message"] == SUMMARY["message"]

    detail = await demo.get(f"calls/{item['id']}")
    assert detail["transcript"] == [
        {"speaker": "caller", "text": "How much is a deep clean?"},
        {"speaker": "assistant", "text": "A deep clean is $220."},
    ]
    [approval] = detail["approvals"]
    assert (approval["kind"], approval["status"]) == ("booking", "pending")

    [person] = await demo.get("customers")
    phones = [c["value"] for c in person["contacts"] if c["kind"] == "phone"]
    assert (person["display_name"], phones, person["calls"]) == ("Dana Reyes", [CALLER], 1)
    assert await demo.get(f"customers/{person['id']}") == person
    # Another caller's call is not on Dana's page.
    other = line.params(number, From="+13125550111")
    assert (await line.post(other)).status_code == 200
    assert len(await demo.get("calls")) == 2
    assert [c["id"] for c in await demo.get(f"calls?customer_id={person['id']}")] == [item["id"]]


async def test_an_erased_transcript_is_not_shown(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    await a_summarised_call(auth, line, number)
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(Call).values(transcript_erased_at=Call.created_at))
    [item] = await demo.get("calls")
    detail = await demo.get(f"calls/{item['id']}")
    assert detail["transcript"] is None and detail["summary"] is not None


async def test_a_decision_is_recorded_once_and_audited(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    await a_summarised_call(auth, line, number)
    [pending] = await demo.get("approvals?status=pending")
    assert pending["customer_name"] == "Dana Reyes" and pending["from_number"] == CALLER
    path = f"approvals/{pending['id']}/decision"
    response = await demo.http.post(path, json={"decision": "approved"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved" and response.json()["decided_at"]
    refused(await demo.http.post(path, json={"decision": "declined"}), 409, "already_decided")
    refused(await demo.http.post(path, json={"decision": "maybe"}), 422, "validation_failed")
    assert await demo.get("approvals?status=pending") == []
    async with line.database.tenant_session(UUID(demo.id)) as session:
        [changes] = (
            await session.scalars(
                select(AuditEntry.changes).where(AuditEntry.action == "approval.decide")
            )
        ).all()
    assert changes == {"decision": "approved"}


async def test_the_home_page_counts_todays_calls(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    before = (await demo.get("dashboard/summary"))["calls"]
    assert before == {
        "today": 0,
        "completed": 0,
        "failed": 0,
        "spam": 0,
        "minutes": 0,
        "new_customers": 0,
        "awaiting_decision": 0,
    }
    await a_summarised_call(auth, line, number)
    use_model(auth, says("Hello."))
    await call(line, number, status="failed")
    after = (await demo.get("dashboard/summary"))["calls"]
    assert after == {
        "today": 2,
        "completed": 1,
        "failed": 1,
        "spam": 0,
        "minutes": 4,  # two calls of 95 seconds, each rounded within the total
        "new_customers": 1,
        "awaiting_decision": 1,
    }
    # Customers added by hand haven't called: they aren't new callers.
    response = await demo.http.post("customers", json={"display_name": "Sam Okafor"})
    assert response.status_code == 201, response.text
    assert (await demo.get("dashboard/summary"))["calls"]["new_customers"] == 1


@pytest.mark.parametrize(
    "path", ["calls", "customers", "approvals", "calls/00000000-0000-0000-0000-000000000000"]
)
async def test_members_cannot_see_callers(line: Line, demo: Shop, path: str) -> None:
    await set_membership(line.database, demo, role="member")
    refused(await demo.http.get(path), 403, "not_allowed")
    assert (await demo.get("dashboard/summary"))["calls"] is None


async def test_another_business_sees_none_of_it(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    await a_summarised_call(auth, line, number)
    [item] = await demo.get("calls")
    [person] = await demo.get("customers")
    [pending] = await demo.get("approvals")
    other = await open_demo(auth)
    assert await other.get("calls") == [] and await other.get("customers") == []
    assert await other.get("approvals") == []
    refused(await other.http.get(f"calls/{item['id']}"), 404, "not_found")
    refused(await other.http.get(f"customers/{person['id']}"), 404, "not_found")
    decided = await other.http.post(
        f"approvals/{pending['id']}/decision", json={"decision": "declined"}
    )
    refused(decided, 404, "not_found")
    await other.http.aclose()
