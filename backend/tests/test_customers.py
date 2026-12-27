"""Customer records: adding, editing, contacts, notes, search and merging duplicates."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models import AuditEntry, Call, CustomerContact, CustomerNote
from app.services import outbox
from app.services.calls import lock_phone
from tests.browser import Auth
from tests.chat import says, use_model
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, refused, set_membership
from tests.test_call_summaries import CALLER, call, summarised

APP = Path(__file__).resolve().parents[1] / "app"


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


async def caller_with_a_request(auth: Auth, line: Line, demo: Shop, number: str) -> dict[str, Any]:
    """Dana rang, gave her name and asked for a booking."""
    use_model(auth, says("A deep clean is $220."), summarised())
    await call(line, number, "How much is a deep clean?")
    await auth.emails("nobody@example.com")  # runs the summary job
    [person] = await demo.get("customers")
    return person  # type: ignore[no-any-return]


async def audit(line: Line, demo: Shop, action: str) -> list[Any]:
    async with line.database.tenant_session(UUID(demo.id)) as session:
        return list(
            (
                await session.scalars(select(AuditEntry.changes).where(AuditEntry.action == action))
            ).all()
        )


def values(person: dict[str, Any], kind: str) -> list[str]:
    return [c["value"] for c in person["contacts"] if c["kind"] == kind]


async def test_an_owner_adds_edits_and_finds_customers(line: Line, demo: Shop) -> None:
    sam = await send(
        demo,
        "POST",
        "customers",
        201,
        display_name="Sam Okafor",
        phone="(312) 555-0142",
        email="Sam@Example.org",
        address="12 Lake Street",
    )
    assert (sam["source"], sam["address"], sam["calls"]) == ("manual", "12 Lake Street", 0)
    assert values(sam, "phone") == ["+13125550142"] and values(sam, "email") == ["sam@example.org"]
    await send(demo, "POST", "customers", 201, display_name="Lee Park")

    edited = await send(demo, "PATCH", f"customers/{sam['id']}", 200, address="")
    assert edited["address"] is None and edited["display_name"] == "Sam Okafor"
    refused(
        await demo.http.patch(f"customers/{sam['id']}", json={"display_name": None}),
        422,
        "validation_failed",
    )

    for q in ("okaf", "555 0142", "5550142", "example.org", "SAM"):
        assert [c["display_name"] for c in await demo.get(f"customers?q={q}")] == ["Sam Okafor"], q
    assert len(await demo.get("customers")) == 2
    assert await demo.get("customers?q=%25") == []  # a wildcard is just a character
    assert await demo.get("customers?q=nobody") == []

    added = await send(
        demo, "POST", f"customers/{sam['id']}/contacts", 201, kind="phone", value="312 555 0143"
    )
    assert values(added, "phone") == ["+13125550142", "+13125550143"]
    again = await send(
        demo, "POST", f"customers/{sam['id']}/contacts", 201, kind="phone", value="+13125550143"
    )
    assert again == added  # adding the same number twice changes nothing
    first = added["contacts"][0]["id"]
    removed = await send(demo, "DELETE", f"customers/{sam['id']}/contacts/{first}", 200)
    assert values(removed, "phone") == ["+13125550143"]

    assert [c["ending"] for c in await audit(line, demo, "customer.contact_add")] == ["0143"]
    assert [c["ending"] for c in await audit(line, demo, "customer.contact_remove")] == ["0142"]


async def test_bad_details_are_refused(demo: Shop) -> None:
    sam = await send(demo, "POST", "customers", 201, display_name="Sam Okafor")
    for body in (
        {"display_name": ""},
        {"display_name": "Sam", "phone": "12"},
        {"display_name": "Sam", "email": "not an email"},
        {"display_name": "Sam", "address": "x" * 501},
        {"display_name": "Sam", "source": "phone"},
    ):
        refused(await demo.http.post("customers", json=body), 422, "validation_failed")
    for body in (
        {"kind": "phone", "value": "hello"},
        {"kind": "email", "value": "a@b"},
        {"kind": "fax", "value": "+13125550100"},
    ):
        refused(
            await demo.http.post(f"customers/{sam['id']}/contacts", json=body),
            422,
            "validation_failed",
        )
    refused(
        await demo.http.post(f"customers/{sam['id']}/notes", json={"body": "  "}),
        422,
        "validation_failed",
    )


async def test_notes_are_kept_and_their_words_stay_out_of_the_audit_log(
    line: Line, demo: Shop
) -> None:
    sam = await send(demo, "POST", "customers", 201, display_name="Sam Okafor")
    path = f"customers/{sam['id']}/notes"
    await send(demo, "POST", path, 201, body="Has a dog. Gate code 4411.")
    notes = await send(demo, "POST", path, 201, body="Prefers mornings.")
    assert [n["body"] for n in notes] == ["Prefers mornings.", "Has a dog. Gate code 4411."]
    assert notes[0]["written_by"] and notes[0]["written_at"]
    await send(demo, "DELETE", f"{path}/{notes[1]['id']}", 204)
    assert [n["body"] for n in await demo.get(path)] == ["Prefers mornings."]
    logged = str(await audit(line, demo, "customer.note_add"))
    logged += str(await audit(line, demo, "customer.note_delete"))
    assert "4411" not in logged and "mornings" not in logged


def test_the_assistant_never_reads_customer_notes() -> None:
    users = [
        str(path.relative_to(APP))
        for path in APP.rglob("*.py")
        if "CustomerNote" in path.read_text() or "customer_notes" in path.read_text()
    ]
    assert sorted(users) == ["models/__init__.py", "models/customers.py", "services/customers.py"]


async def test_a_duplicate_number_is_refused_until_merged(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    dana = await caller_with_a_request(auth, line, demo, number)
    manual = await send(demo, "POST", "customers", 201, display_name="Dana R.")
    taken = await demo.http.post(
        f"customers/{manual['id']}/contacts", json={"kind": "phone", "value": CALLER}
    )
    refused(taken, 409, "contact_taken")
    refused(
        await demo.http.post("customers", json={"display_name": "X", "phone": CALLER}),
        409,
        "contact_taken",
    )
    assert len(await demo.get("customers")) == 2  # the refused one left nothing behind
    assert values(await demo.get(f"customers/{dana['id']}"), "phone") == [CALLER]


async def test_a_merge_moves_everything_and_later_calls_follow(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    dana = await caller_with_a_request(auth, line, demo, number)
    await send(demo, "POST", f"customers/{dana['id']}/notes", 201, body="Asked about Fridays.")
    kept = await send(
        demo, "POST", "customers", 201, display_name="Dana Reyes-Moore", email="dana@example.org"
    )
    await send(demo, "POST", f"customers/{kept['id']}/notes", 201, body="Pays by check.")

    merged = await send(demo, "POST", f"customers/{kept['id']}/merge", 200, other_id=dana["id"])
    assert merged["display_name"] == "Dana Reyes-Moore"  # the kept name is not overwritten
    assert values(merged, "phone") == [CALLER] and values(merged, "email") == ["dana@example.org"]
    assert merged["calls"] == 1
    assert len(await demo.get(f"customers/{kept['id']}/notes")) == 2
    [request] = await demo.get("approvals")
    assert request["customer_id"] == kept["id"]
    assert [c["customer_id"] for c in await demo.get("calls")] == [kept["id"]]

    gone = await demo.get(f"customers/{dana['id']}")
    assert gone["merged_into_id"] == kept["id"] and gone["contacts"] == [] and gone["calls"] == 0
    assert [c["id"] for c in await demo.get("customers")] == [kept["id"]]
    refused(
        await demo.http.patch(f"customers/{dana['id']}", json={"address": "x"}),
        409,
        "already_merged",
    )
    refused(
        await demo.http.post(f"customers/{kept['id']}/merge", json={"other_id": dana["id"]}),
        409,
        "already_merged",
    )
    refused(
        await demo.http.post(f"customers/{kept['id']}/merge", json={"other_id": kept["id"]}),
        422,
        "same_customer",
    )
    [logged] = await audit(line, demo, "customer.merge")
    assert logged == {
        "merged": dana["id"],
        "automations": 0,
        "automation_runs": 0,
        "outbound_calls": 0,
        "contacts": 1,
        "calls": 1,
        "requests": 1,
        "notes": 1,
        "leads": 1,
        "tasks": 0,  # Dana asked for a booking, not a callback
        "appointments": 0,
        "documents": 0,
        "emails": 0,
    }
    [lead] = await demo.get("leads")  # made from Dana's booking request, and moved with her
    assert lead["customer_id"] == kept["id"]

    # Dana rings again: the call goes to the record that was kept.
    assert (await line.post(line.params(number, From=CALLER))).status_code == 200
    assert (await demo.get(f"customers/{kept['id']}"))["calls"] == 2


async def test_a_name_the_kept_record_lacks_comes_across(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    dana = await caller_with_a_request(auth, line, demo, number)
    # A caller who never gave a name, merged into Dana.
    assert (await line.post(line.params(number, From="+13125550111"))).status_code == 200
    [nameless] = [c for c in await demo.get("customers") if c["display_name"] is None]
    merged = await send(demo, "POST", f"customers/{nameless['id']}/merge", 200, other_id=dana["id"])
    assert merged["display_name"] == "Dana Reyes"


async def test_calls_arriving_during_a_merge_land_on_the_kept_record(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    dana = await caller_with_a_request(auth, line, demo, number)
    kept = await send(demo, "POST", "customers", 201, display_name="Dana Reyes")
    results = await asyncio.gather(
        demo.http.post(f"customers/{kept['id']}/merge", json={"other_id": dana["id"]}),
        *(line.post(line.params(number, From=CALLER)) for _ in range(5)),
    )
    assert [r.status_code for r in results] == [200] * 6
    async with line.database.tenant_session(UUID(demo.id)) as session:
        owners = set((await session.scalars(select(Call.customer_id))).all())
        contacts = set((await session.scalars(select(CustomerContact.customer_id))).all())
    assert owners == contacts == {UUID(kept["id"])}


async def test_a_merge_waits_for_a_call_that_is_finding_its_customer(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    dana = await caller_with_a_request(auth, line, demo, number)
    kept = await send(demo, "POST", "customers", 201, display_name="Dana Reyes")
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await lock_phone(session, UUID(demo.id), CALLER)  # as a call from Dana's number does
        merging = asyncio.create_task(
            demo.http.post(f"customers/{kept['id']}/merge", json={"other_id": dana["id"]})
        )
        await asyncio.sleep(0.5)
        assert not merging.done(), "the merge went ahead while a call was finding its customer"
        # The call then saves a record pointing at Dana, as a call does. This must not deadlock
        # with the merge, which is waiting for the number.
        session.add(CustomerNote(tenant_id=UUID(demo.id), customer_id=UUID(dana["id"]), body="x"))
        await asyncio.wait_for(session.flush(), timeout=5)
    assert (await merging).status_code == 200
    assert len(await demo.get(f"customers/{kept['id']}/notes")) == 1  # moved by the merge


async def test_members_cannot_change_customers(line: Line, demo: Shop) -> None:
    sam = await send(demo, "POST", "customers", 201, display_name="Sam Okafor")
    await set_membership(line.database, demo, role="member")
    for method, path, body in (
        ("GET", "customers", None),
        ("POST", "customers", {"display_name": "Lee"}),
        ("PATCH", f"customers/{sam['id']}", {"address": "x"}),
        ("POST", f"customers/{sam['id']}/notes", {"body": "x"}),
        ("GET", f"customers/{sam['id']}/notes", None),
        ("POST", f"customers/{sam['id']}/merge", {"other_id": sam["id"]}),
    ):
        refused(await demo.http.request(method, path, json=body), 403, "not_allowed")


async def test_another_business_can_neither_see_nor_merge(auth: Auth, demo: Shop) -> None:
    sam = await send(
        demo, "POST", "customers", 201, display_name="Sam Okafor", phone="+13125550142"
    )
    note = (await send(demo, "POST", f"customers/{sam['id']}/notes", 201, body="Private."))[0]
    other = await open_demo(auth)
    try:
        theirs = await send(other, "POST", "customers", 201, display_name="Theirs")
        # The same number in another business is a different customer, not a conflict.
        await send(
            other,
            "POST",
            f"customers/{theirs['id']}/contacts",
            201,
            kind="phone",
            value="+13125550142",
        )
        assert await other.get("customers?q=Sam") == []
        for method, path, body in (
            ("GET", f"customers/{sam['id']}", None),
            ("PATCH", f"customers/{sam['id']}", {"address": "x"}),
            ("GET", f"customers/{sam['id']}/notes", None),
            ("DELETE", f"customers/{sam['id']}/notes/{note['id']}", None),
            ("POST", f"customers/{theirs['id']}/merge", {"other_id": sam["id"]}),
            ("POST", f"customers/{sam['id']}/merge", {"other_id": theirs["id"]}),
        ):
            refused(await other.http.request(method, path, json=body), 404, "not_found")
        assert len(await demo.get(f"customers/{sam['id']}/notes")) == 1
    finally:
        await other.http.aclose()
