"""Zapier: a key opens one business and a few things in it, and only Zapier is ever told."""

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.zapier import router
from app.config import REPO_ROOT
from app.integrations.mock.billing import MockBilling
from app.integrations.zapier import Zapier, ZapierError, is_zapier
from app.models import AuditEntry, OutboxEvent, ZapierConnection
from app.services import automation_events, integration_events, outbox, plans, zapier
from app.services.integration_events import ZAPIER_EVENTS
from tests.browser import Auth
from tests.chat import says, use_model
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_call_summaries import call, summarised
from tests.test_documents import send
from tests.test_quickbooks import close, customer, invoice, work

KEY = "integrations/zapier/key"
ZAPIER_APP = REPO_ROOT / "zapier"
APP = "https://zapier.com/developer/public-invite/1/abc/"


@dataclass
class There:
    """Zapier's side: what it was told, and how it answers."""

    told: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    status: int = 200

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.told.append((str(request.url), json.loads(request.content)))
        return httpx.Response(self.status, headers={"location": "https://example.com/"})


@pytest.fixture
def there(auth: Auth) -> There:
    made = There()
    app = Zapier(APP, transport=httpx.MockTransport(made.handle))
    auth.app.state.resources.zapier = auth.worker._zapier = app
    return made


@pytest.fixture
async def shop(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_shop(auth)
    yield shop
    await shop.http.aclose()


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@dataclass
class Robot:
    """The Zapier app: a key, and no browser headers or cookies."""

    http: AsyncClient

    async def ask(self, method: str, path: str, status: int, **body: Any) -> Any:
        response = await self.http.request(method, path, json=body or None)
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    async def turn_on(self, event: str, path: str = "1/a") -> str:
        url = f"https://hooks.zapier.com/hooks/standard/{path}/"
        return str((await self.ask("POST", "hooks", 201, event=event, target_url=url))["id"])


def robot(auth: Auth, key: str) -> Robot:
    http = auth.browser()
    http.base_url = httpx.URL("http://localhost/api/v1/zapier/")
    http.headers = httpx.Headers({"Authorization": f"Bearer {key}"})
    return Robot(http)


async def new_key(shop: Shop) -> str:
    return str((await send(shop, "POST", KEY, 201))["key"])


async def state(shop: Shop) -> dict[str, Any]:
    found: dict[str, Any] = (await shop.get("integrations"))["zapier"]
    return found


# The key


async def test_the_key_is_shown_once_and_only_its_hash_is_kept(
    auth: Auth, shop: Shop, there: There, owner: AsyncConnection
) -> None:
    before = await state(shop)
    assert (before["app_url"], before["connected"]) == (APP, False)
    key = await new_key(shop)
    assert key.startswith("zk_") and len(key) > 40
    found = await state(shop)
    assert found["connected"] and found["key_ending"] == key[-4:]
    assert found["last_used_at"] is None and key not in json.dumps(found)
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        kept = (await session.scalars(select(ZapierConnection))).one()
        assert key not in (kept.key_hash, kept.key_ending)
        log = (await session.scalars(select(AuditEntry).order_by(AuditEntry.id.desc()))).first()
    assert log and log.action == "zapier.key" and log.changes is None

    me = await robot(auth, key).ask("GET", "me", 200)
    assert me == {"id": shop.id, "name": "Example Co"}
    assert (await state(shop))["last_used_at"]


async def test_a_new_key_or_disconnecting_ends_the_old_one_and_its_zaps(
    auth: Auth, shop: Shop, there: There
) -> None:
    first = robot(auth, await new_key(shop))
    await first.turn_on("customer_added")
    assert (await state(shop))["events"] == ["customer_added"]
    second = robot(auth, await new_key(shop))
    await first.ask("GET", "me", 401)
    assert (await state(shop))["events"] == []
    await second.turn_on("customer_added")
    await customer(shop)
    await send(shop, "DELETE", "integrations/zapier", 204)
    await second.ask("GET", "me", 401)
    await work(auth)
    assert there.told == [] and not (await state(shop))["connected"]
    refused(await shop.http.delete("integrations/zapier"), 404, "not_connected")


async def test_only_an_owner_holds_the_key(auth: Auth, shop: Shop, there: There) -> None:
    for role in ("admin", "member"):
        await set_membership(auth.app.state.resources.database, shop, role=role)
        refused(await shop.http.post(KEY), 403, "not_allowed")
        refused(await shop.http.delete("integrations/zapier"), 403, "not_allowed")


async def test_every_request_needs_a_working_key(auth: Auth, shop: Shop, there: There) -> None:
    key = await new_key(shop)
    changed = key[:-1] + ("A" if key[-1] != "A" else "B")
    wrong = ["", "Bearer", f"Bearer {changed}", f"Basic {key}", key, "Bearer zk_", f"Bearer {key}x"]
    paths = {(m, r.path) for r in router.routes for m in r.methods}  # type: ignore[attr-defined]
    assert len(paths) == 7
    for method, path in paths:
        path = path.removeprefix("/zapier/").format(hook_id=uuid4(), event="lead_added")
        for header in wrong:
            made = robot(auth, "")
            made.http.headers = httpx.Headers({"Authorization": header} if header else {})
            refused(await made.http.request(method, path, json={}), 401, "key_refused")
    # A signed-in owner's browser isn't a key, and a key isn't a signed-in owner.
    refused(await shop.http.get("zapier/me"), 401, "key_refused")
    made = robot(auth, key)
    made.http.base_url = httpx.URL("http://localhost/api/v1/")
    made.http.headers["X-Tenant-Id"] = shop.id
    refused(await made.http.get("customers"), 401, "not_signed_in")


async def test_a_key_opens_one_business(auth: Auth, shop: Shop, there: There) -> None:
    other = await open_shop(auth)
    mine, theirs = robot(auth, await new_key(shop)), robot(auth, await new_key(other))
    await customer(other, "Private Person")
    hook = await theirs.turn_on("lead_added")
    mine.http.headers["X-Tenant-Id"] = other.id  # means nothing here
    assert (await mine.ask("GET", "me", 200))["id"] == shop.id
    assert await mine.ask("GET", "samples/customer_added", 200) == []
    await mine.ask("DELETE", f"hooks/{hook}", 204)  # not theirs to remove, and no hint of it
    assert (await state(other))["events"] == ["lead_added"]
    await mine.turn_on("customer_added")
    await customer(other)
    await mine.ask("POST", "customers", 201, name="Mine")
    await work(auth)
    assert there.told == []
    assert [c["display_name"] for c in await shop.get("customers")] == ["Mine"]
    await other.http.aclose()


async def test_requests_are_limited(
    auth: Auth, shop: Shop, there: There, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.auth import rate_limit

    monkeypatch.setattr(rate_limit, "ZAPIER", rate_limit.Limit("zapier", 2, 60))
    made = robot(auth, await new_key(shop))
    await made.ask("GET", "me", 200)
    await made.ask("GET", "me", 200)
    response = await made.http.get("me")
    refused(response, 429, "too_many_attempts")
    assert int(response.headers["retry-after"]) > 0


async def test_a_site_without_it_says_so(auth: Auth, shop: Shop) -> None:
    assert (await state(shop))["app_url"] is None
    refused(await shop.http.post(KEY), 409, "zapier_not_set_up")


# Being told


async def test_a_zap_is_told_once_of_what_happened_after_it_was_on(
    auth: Auth, shop: Shop, there: There
) -> None:
    made = robot(auth, await new_key(shop))
    await customer(shop, "Too Early")
    hook = await made.turn_on("customer_added")
    assert await made.turn_on("customer_added") == hook  # asked twice, on once
    await made.turn_on("customer_added", "1/b")  # another Zap
    who = await customer(shop, "Avery Example", email="avery@example.com", phone="312 555 0123")
    await work(auth)
    assert sorted(u for u, _ in there.told) == [
        "https://hooks.zapier.com/hooks/standard/1/a/",
        "https://hooks.zapier.com/hooks/standard/1/b/",
    ]
    assert there.told[0][1] | {"created_at": ""} == {
        "id": who,
        "name": "Avery Example",
        "phone": "+13125550123",
        "email": "avery@example.com",
        "address": None,
        "created_at": "",
    }
    await made.ask("DELETE", f"hooks/{hook}", 204)
    await made.ask("DELETE", f"hooks/{hook}", 204)
    await customer(shop)
    await work(auth)
    assert len(there.told) == 3
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        logged = (await session.scalars(select(AuditEntry).order_by(AuditEntry.id))).all()
    added = [x for x in logged if x.action == "zapier.hook_add"]
    assert [(x.actor_type, x.actor_id) for x in added] == [("system", None)] * 2
    assert added[0].changes == {"event": "customer_added", "by": "zapier"}


async def test_every_event_is_told(auth: Auth, line: Line, shop: Shop, there: There) -> None:
    made = robot(auth, await new_key(shop))
    for event in ZAPIER_EVENTS:
        await made.turn_on(event, event)
    who = await customer(shop, "Avery Example")
    lead = await send(shop, "POST", "leads", 201, customer_id=who, title="Deep clean")
    await send(shop, "PATCH", f"leads/{lead['id']}", 200, stage="won", estimated_value_cents=12345)
    task = await send(shop, "POST", "tasks", 201, title="Order keys", customer_id=who)
    await send(shop, "PATCH", f"tasks/{task['id']}", 200, done=True)
    quote = await invoice(shop, kind="quote", customer_id=who)
    await close(shop, quote, "accepted")
    bill = await invoice(shop, customer_id=who, tax=825)
    await close(shop, bill, "paid")
    starts = (datetime.now(UTC) + timedelta(days=30)).replace(hour=16, minute=0, second=0)
    visit = await send(
        shop,
        "POST",
        "appointments",
        201,
        title="Visit",
        customer_id=who,
        starts_at=starts.isoformat(),
        minutes=60,
    )
    await work(auth)
    told = {url.split("/")[-2]: record for url, record in there.told}
    assert set(told) == set(ZAPIER_EVENTS) - {"caller_message"}
    assert len(there.told) == len(told)
    for name, record in told.items():
        if name != "customer_added":
            assert (record["customer_id"], record["customer_name"]) == (who, "Avery Example")
    assert told["lead_won"]["estimated_value"] == "123.45"
    assert told["quote_accepted"]["number"] == "Q-0001"
    paid = told["invoice_paid"]
    assert (paid["id"], paid["number"], paid["total"], paid["tax"], paid["status"]) == (
        bill["id"],
        "INV-0001",
        "64.95",
        "4.95",
        "paid",
    )
    assert told["appointment_confirmed"]["id"] == visit["id"]
    assert told["task_done"]["done_at"] and told["task_added"]["title"] == "Order keys"
    # What a Zap is made with has the same fields as what it is later told.
    for name, record in told.items():
        (sample, *_) = await made.ask("GET", f"samples/{name}", 200)
        assert set(sample) == set(record)
    # And so do the examples in the app that Zapier runs.
    known = json.loads((ZAPIER_APP / "samples.json").read_text())
    for name, kind in {
        "lead_added": "lead",
        "appointment_confirmed": "appointment",
        "invoice_paid": "document",
        "task_added": "task",
    }.items():
        assert set(told[name]) == set(known[kind]) | set(known["of_customer"])
    assert set(told["customer_added"]) == set(known["customer"])


def test_the_app_zapier_runs_offers_the_same_events() -> None:
    assert set(json.loads((ZAPIER_APP / "events.json").read_text())) == set(ZAPIER_EVENTS)


def test_events_that_wait_are_not_offered() -> None:
    from typing import get_args

    known = set(get_args(automation_events.Trigger))
    extra = {"appointment_confirmed", "invoice_issued"}
    assert set(ZAPIER_EVENTS) - known == extra
    assert not {"quote_unanswered", "invoice_unpaid", "schedule"} & set(ZAPIER_EVENTS)


async def test_a_gone_zap_is_forgotten(auth: Auth, shop: Shop, there: There) -> None:
    await robot(auth, await new_key(shop)).turn_on("customer_added")
    there.status = 410
    await customer(shop)
    await work(auth)
    assert (await state(shop))["events"] == []


@pytest.mark.parametrize("status", [500, 429, 302, 404])
async def test_a_zapier_that_does_not_take_it_is_tried_again(
    auth: Auth, shop: Shop, there: There, status: int
) -> None:
    hook = await robot(auth, await new_key(shop)).turn_on("customer_added")
    who = await customer(shop)
    await work(auth)
    there.status = status
    resources = auth.app.state.resources

    async def again() -> None:
        await zapier.tell(
            resources.database,
            resources.zapier,
            UUID(shop.id),
            hook_id=UUID(hook),
            event="customer_added",
            subject_id=UUID(who),
            plans_on=False,
        )

    with pytest.raises(ZapierError):
        await again()
    assert all(url.startswith("https://hooks.zapier.com/") for url, _ in there.told)
    assert (await state(shop))["events"] == ["customer_added"]
    there.status = 200
    await again()
    assert len(there.told) == 3


BAD = [
    "http://hooks.zapier.com/x",
    "https://zapier.com.example.com/x",
    "https://example.com/zapier.com",
    "https://notzapier.com/x",
    "https://zapier.com@example.com/x",
    "https://user@hooks.zapier.com/x",
    "https://hooks.zapier.com:8443/x",
    "https://hooks.zapier.com:x/",
    "https://127.0.0.1/x",
    "https://example.com\\.zapier.com/x",
    "https://hooks.zapier.com/\n",
    "zapier.com",
    "",
]


async def test_only_zapier_is_ever_told(auth: Auth, shop: Shop, there: There) -> None:
    assert is_zapier("https://hooks.zapier.com/hooks/standard/1/2/")
    made = robot(auth, await new_key(shop))
    app = auth.app.state.resources.zapier
    for url in BAD:
        assert not is_zapier(url)
        answer = await made.http.post("hooks", json={"event": "lead_added", "target_url": url})
        refused(answer, 422, "not_zapier")
        assert not await app.tell(url, {})
    assert there.told == []


async def test_an_event_or_number_of_zaps_out_of_bounds(
    auth: Auth, shop: Shop, there: There, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(zapier, "MOST_HOOKS", 2)
    made = robot(auth, await new_key(shop))
    for n in range(2):
        await made.turn_on("lead_added", str(n))
    url = "https://hooks.zapier.com/3"
    answer = await made.http.post("hooks", json={"event": "lead_added", "target_url": url})
    refused(answer, 409, "too_many")
    answer = await made.http.post("hooks", json={"event": "invoice_unpaid", "target_url": url})
    refused(answer, 422, "validation_failed")


async def test_a_callers_message_is_told(
    auth: Auth, line: Line, shop: Shop, there: There, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))
    number = new_number()
    await give_number(line.database, shop.id, number)
    await robot(auth, await new_key(shop)).turn_on("caller_message")
    use_model(auth, says("Noted."), summarised(message="Please ring me", owner_decisions=[]))
    await call(line, number, "Please ring me, it is Avery")
    await work(auth)
    ((_, record),) = there.told
    assert record["message"] == "Please ring me" and record["customer_id"]
    # The message as the owner gets it; never the transcript or the whole call.
    assert set(record) == {
        "id",
        "caller_name",
        "summary",
        "message",
        "urgent",
        "received_at",
        "customer_id",
        "customer_name",
        "customer_phone",
        "customer_email",
    }


# Adding


async def test_a_customer_is_added_or_found(auth: Auth, shop: Shop, there: There) -> None:
    made = robot(auth, await new_key(shop))
    first = await made.ask(
        "POST", "customers", 201, name="Avery Example", phone="(312) 555-0123", email=""
    )
    assert (first["phone"], first["email"], first["new"]) == ("+13125550123", None, True)
    same = await made.ask("POST", "customers", 201, name="Somebody Else", phone="+13125550123")
    assert (same["id"], same["name"], same["new"]) == (first["id"], "Avery Example", False)
    lead = await made.ask(
        "POST", "leads", 201, name="Avery Example", phone="3125550123", title="Deep clean"
    )
    assert lead["customer_id"] == first["id"] and lead["estimated_value"] is None
    task = await made.ask("POST", "tasks", 201, title="Call", due_at="2027-01-08T09:00:00-06:00")
    assert task["due_at"] == "2027-01-08T15:00:00+00:00"
    assert [len(await shop.get(x)) for x in ("customers", "leads", "tasks")] == [1, 1, 1]
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        logged = (await session.scalars(select(AuditEntry))).all()
    for action in ("customer.create", "lead.create", "task.create"):
        (entry,) = [x for x in logged if x.action == action]
        assert (entry.actor_type, entry.actor_id) == ("system", None)
        assert entry.changes and entry.changes["by"] == "zapier"


async def test_nothing_else_is_taken(auth: Auth, shop: Shop, there: There) -> None:
    made = robot(auth, await new_key(shop))
    for path, body in (
        ("leads", {"name": "A", "title": "B", "estimated_value_cents": 5}),
        ("customers", {"name": "A", "tenant_id": str(uuid4())}),
        ("customers", {"name": ""}),
        ("customers", {"name": "A", "phone": "123"}),
        ("customers", {"name": "A", "address": "x" * 501}),
        ("tasks", {"title": "A", "remind_at": "2027-01-08T09:00:00-06:00"}),
        ("tasks", {"title": "A", "due_at": "2027-01-08T09:00:00"}),
    ):
        refused(await made.http.post(path, json=body), 422, "validation_failed")
    assert await shop.get("customers") == []


async def test_a_zap_is_not_told_of_its_own_work(auth: Auth, shop: Shop, there: There) -> None:
    """Or one that adds a customer for each customer added would never stop."""
    made = robot(auth, await new_key(shop))
    for event in ("customer_added", "lead_added", "task_added"):
        await made.turn_on(event)
    await made.ask("POST", "leads", 201, name="A", title="B")
    await made.ask("POST", "tasks", 201, title="C")
    await work(auth)
    assert there.told == []


async def test_what_is_rolled_back_is_never_told(auth: Auth, shop: Shop, there: There) -> None:
    await robot(auth, await new_key(shop)).turn_on("customer_added")
    database = auth.app.state.resources.database
    with pytest.raises(RuntimeError):
        async with database.tenant_session(UUID(shop.id)) as session:
            await integration_events.tell_zapier(session, UUID(shop.id), "customer_added", uuid4())
            raise RuntimeError
    async with database.tenant_session(UUID(shop.id)) as session:
        jobs = await session.scalars(
            select(OutboxEvent.id).where(OutboxEvent.kind == "zapier_event")
        )
        assert jobs.all() == []


async def test_only_with_a_plan_that_has_it(auth: Auth, shop: Shop, there: There) -> None:
    auth.app.state.resources.billing = auth.worker._billing = MockBilling()

    async def plan(key: str) -> None:
        await plans.set_plan(
            auth.app.state.resources.database,
            tenant_id=UUID(shop.id),
            plan_key=key,
            reason="A test",
        )

    await plan("professional")
    found = await state(shop)
    assert (found["included"], found["plans"]) == (False, ["Executive", "Premier"])
    refused(await shop.http.post(KEY), 402, "plan_no_zapier")
    await plan("executive")
    made = robot(auth, await new_key(shop))
    hook = await made.turn_on("customer_added")
    await plan("professional")
    await customer(shop)
    await work(auth)
    assert there.told == []

    async def check(send: Callable[[], Any]) -> None:
        answer: Response = await send()
        refused(answer, 402, "plan_no_zapier")

    await check(lambda: made.http.get("me"))
    await check(lambda: made.http.get("samples/lead_added"))
    await check(lambda: made.http.post("customers", json={"name": "A"}))
    await check(lambda: made.http.post("leads", json={"name": "A", "title": "B"}))
    await check(lambda: made.http.post("tasks", json={"title": "B"}))
    url = "https://hooks.zapier.com/2"
    await check(lambda: made.http.post("hooks", json={"event": "lead_added", "target_url": url}))
    await made.ask("DELETE", f"hooks/{hook}", 204)  # turning a Zap off always works
    await send(shop, "DELETE", "integrations/zapier", 204)


async def test_the_key_lookup_gives_out_nothing_else(auth: Auth, shop: Shop, there: There) -> None:
    await new_key(shop)
    async with auth.app.state.resources.database.system_session() as session:
        assert (await session.execute(select(ZapierConnection))).all() == []
        found = await session.scalar(text("SELECT tenant_for_zapier_key('%')"))
        assert found is None


async def test_the_page_counts_other_connections(shop: Shop) -> None:
    found = await shop.get("integrations")
    assert (found["calendars"], found["calendar_problems"], found["phone_numbers"]) == (0, 0, 0)
