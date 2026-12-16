"""A caller who gives another name than the customer their number belongs to: flagged on the
call and on its quote, and settled only by the owner, by renaming, splitting off or keeping."""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models import AuditEntry, CustomerContact
from app.services import outbox
from app.services.names import names_differ
from tests.browser import Auth
from tests.chat import says, use_model, uses
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused
from tests.test_call_summaries import CALLER, call, call_emails, summarised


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


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))


def test_a_name_that_only_adds_to_the_other_is_the_same_person() -> None:
    assert names_differ("Jason", "Brian Williams")
    assert names_differ("Jason Reyes", "Jason Smith")
    assert not names_differ("Jason", "jason reyes")
    assert not names_differ("Jason Reyes", "JASON")
    assert not names_differ("Dr. Jason Reyes", "dr jason reyes")
    assert not names_differ(None, "Brian Williams")
    assert not names_differ("Jason", None)
    assert not names_differ("Jason", "")


async def two_callers(auth: Auth, line: Line, demo: Shop) -> dict[str, Any]:
    """Jason calls; then someone else calls from the same phone and asks for a quote."""
    number = new_number()
    await give_number(line.database, demo.id, number)
    use_model(auth, says("Hello Jason."), summarised(caller_name="Jason", owner_decisions=[]))
    await call(line, number, "Hi, it's Jason.")
    await call_emails(auth, line, demo)
    use_model(
        auth,
        uses("draft_quote", items=[{"service": "Deep clean", "quantity": 1}]),
        says("The owner will send it."),
        summarised(caller_name="Brian Williams", owner_decisions=[]),
    )
    await call(line, number, "This is Brian Williams. A quote for a deep clean, please.")
    await call_emails(auth, line, demo)
    second, first = await demo.get("calls")
    [quote] = await demo.get("documents")
    return {"first": first, "second": second, "quote": quote}


async def test_another_name_on_a_known_number_is_flagged_on_the_call_and_quote(
    auth: Auth, line: Line, demo: Shop
) -> None:
    made = await two_callers(auth, line, demo)
    first, second = made["first"], made["second"]
    assert first["caller_name_differs"] is False
    assert second["caller_name_differs"] is True
    assert second["customer_name"] == "Jason"  # nothing changed by itself
    assert second["summary"]["caller_name"] == "Brian Williams"
    quote = await demo.get(f"documents/{made['quote']['id']}")
    assert (quote["customer_name"], quote["caller_said"]) == ("Jason", "Brian Williams")
    assert quote["call_id"] == second["id"]
    refused(
        await demo.http.post(f"calls/{first['id']}/caller-name", json={"choice": "rename"}),
        409,
        "names_match",
    )


async def test_moving_the_call_to_a_new_customer_takes_its_quote_but_not_the_number(
    auth: Auth, line: Line, demo: Shop
) -> None:
    made = await two_callers(auth, line, demo)
    jason = made["second"]["customer_id"]
    response = await demo.http.post(
        f"calls/{made['second']['id']}/caller-name", json={"choice": "new_customer"}
    )
    assert response.status_code == 200, response.text
    moved = response.json()
    assert moved["customer_name"] == "Brian Williams" and moved["caller_name_differs"] is False
    assert moved["customer_id"] != jason
    quote = await demo.get(f"documents/{made['quote']['id']}")
    assert (quote["customer_id"], quote["caller_said"]) == (moved["customer_id"], None)
    assert (await demo.get(f"customers/{jason}"))["display_name"] == "Jason"
    async with line.database.tenant_session(UUID(demo.id)) as session:
        owners = (
            await session.scalars(
                select(CustomerContact.customer_id).where(CustomerContact.value == CALLER)
            )
        ).all()
        changes = await session.scalar(
            select(AuditEntry.changes).where(AuditEntry.action == "call.caller_name")
        )
    assert [str(o) for o in owners] == [jason]  # the number stays with the first customer
    assert changes == {
        "choice": "new_customer",
        "requests": 0,
        "leads": 0,
        "tasks": 0,
        "appointments": 0,
        "documents": 1,
    }
    assert "Brian" not in str(changes) and "Jason" not in str(changes)


async def test_renaming_or_keeping_settles_it(auth: Auth, line: Line, demo: Shop) -> None:
    made = await two_callers(auth, line, demo)
    second = made["second"]
    kept = await demo.http.post(f"calls/{second['id']}/caller-name", json={"choice": "keep"})
    assert kept.status_code == 200 and kept.json()["caller_name_differs"] is False
    assert kept.json()["customer_name"] == "Jason"
    assert (await demo.get(f"documents/{made['quote']['id']}"))["caller_said"] is None
    refused(
        await demo.http.post(f"calls/{second['id']}/caller-name", json={"choice": "rename"}),
        409,
        "names_match",
    )


async def test_renaming_gives_the_customer_the_callers_name(
    auth: Auth, line: Line, demo: Shop
) -> None:
    made = await two_callers(auth, line, demo)
    second = made["second"]
    renamed = await demo.http.post(f"calls/{second['id']}/caller-name", json={"choice": "rename"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["customer_name"] == "Brian Williams"
    assert (await demo.get(f"customers/{second['customer_id']}"))["display_name"] == (
        "Brian Williams"
    )
    # The first call is now the one whose caller gave another name.
    assert (await demo.get(f"calls/{made['first']['id']}"))["caller_name_differs"] is True


async def test_another_business_cant_settle_it(auth: Auth, line: Line, demo: Shop) -> None:
    made = await two_callers(auth, line, demo)
    other = await open_shop(auth)
    try:
        refused(
            await other.http.post(
                f"calls/{made['second']['id']}/caller-name", json={"choice": "rename"}
            ),
            404,
            "not_found",
        )
    finally:
        await other.http.aclose()
    assert (await demo.get(f"calls/{made['second']['id']}"))["caller_name_differs"] is True
