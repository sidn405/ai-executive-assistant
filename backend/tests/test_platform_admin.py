"""The site operator's admin page: who gets in, what it shows, and what it writes down."""

import base64
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from app import operator as command_line
from app.auth import totp
from app.config import Settings
from app.integrations.mock.billing import MockBilling
from app.models import AuditEntry, PlatformAccess, Subscription, TenantSpend, UserSession
from app.services import plans
from tests.browser import PASSWORD, Auth, login
from tests.chat import ask, new_chat, says, use_model
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused, sign_up
from tests.test_plans import finished_call

WHY = "The owner asked about a bill"
VALUES = {
    "price_cents": 2999,
    "call_minutes": 0,
    "chats": 150,
    "extra_minute_cents": None,
    "daily_ai_limit_micros": 1_000_000,
    "newsletter_emails": 0,
    "more_businesses": False,
    "automations": False,
    "supplies": False,
    "quickbooks": False,
    "zapier": False,
    "outbound_calls": False,
    "colleagues": False,
}
EXTRAS = [name for name, value in VALUES.items() if value is False]


class Admin:
    def __init__(self, auth: Auth, http: AsyncClient, key: bytes) -> None:
        self.auth, self.http, self.key = auth, http, key
        self.step = int(time.time() // totp.STEP_SECONDS)

    def code(self, offset: int = 0) -> str:
        return totp.code_at(self.key, self.step + offset)

    async def unlock(self, code: str | None = None, password: str = PASSWORD) -> Any:
        body = {"password": password, "code": code or self.code()}
        return await self.http.post("platform-admin/unlock", json=body)

    async def log(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = (await self.http.get("platform-admin/log")).json()
        return found

    async def listed(self, shop: Shop) -> dict[str, Any]:
        board = (await self.http.get("platform-admin/businesses")).json()
        [found] = [b for b in board["businesses"] if b["id"] == shop.id]
        return dict(found)


@pytest.fixture
async def locked(auth: Auth) -> AsyncIterator[Admin]:
    """Signed in as the operator, with the admin page still shut."""
    http = await sign_up(auth)
    key = totp.new_key()  # a new one each time, so tests don't spend each other's codes
    settings = auth.app.state.settings
    settings.platform_admin_email = (await http.get("auth/me")).json()["email"].upper()
    settings.platform_admin_code_key = SecretStr(key)
    yield Admin(auth, http, totp.decode_key(key))
    await http.aclose()


@pytest.fixture
async def admin(locked: Admin) -> Admin:
    assert (await locked.unlock()).status_code == 200
    return locked


def test_codes_follow_the_standard() -> None:
    key = b"12345678901234567890"  # RFC 6238, appendix B, last six digits
    for now, code in ((59, "287082"), (1111111109, "081804"), (20000000000, "353130")):
        assert totp.matching_step(key, code, now) == now // 30
    assert totp.matching_step(key, "287082", 59 + 30) == 1  # one step late is allowed
    assert totp.matching_step(key, "287082", 59 + 60) is None
    assert totp.decode_key(base64.b32encode(key).decode().lower()) == key


ROUTES = [
    ("GET", "lock", None),
    ("POST", "lock", None),
    ("POST", "unlock", {"password": PASSWORD, "code": "123456"}),
    ("GET", "businesses", None),
    ("POST", "businesses/{id}/view", {"reason": WHY}),
    ("PUT", "businesses/{id}/plan", {"plan": "premier", "reason": WHY}),
    ("POST", "businesses/{id}/resume-newsletters", {"reason": WHY}),
    ("POST", "businesses/{id}/suspend", {"reason": WHY}),
    ("POST", "businesses/{id}/reinstate", {"reason": WHY}),
    ("PUT", "plans/essential", VALUES | {"reason": WHY}),
    ("GET", "log", None),
]


def test_every_route_is_covered(auth: Auth) -> None:
    paths = auth.app.openapi()["paths"]
    found = {
        (method.upper(), path.removeprefix("/api/v1/platform-admin/"))
        for path, methods in paths.items()
        if "/platform-admin/" in path
        for method in methods
    }
    names = {"businesses/{id}": "businesses/{business_id}", "plans/essential": "plans/{key}"}
    covered = set()
    for method, path, _ in ROUTES:
        for ours, theirs in names.items():
            path = path.replace(ours, theirs)
        covered.add((method, path))
    assert found == covered


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
async def test_an_owner_who_is_not_the_operator_gets_nothing(
    locked: Admin, shop: Shop, method: str, path: str, body: Any
) -> None:
    url = f"platform-admin/{path.format(id=shop.id)}"
    refused(await shop.http.request(method, url, json=body), 404, "not_found")
    assert (await shop.get("auth/me"))["site_operator"] is False
    stranger = locked.auth.browser()
    stranger.base_url = "http://localhost/api/v1/"
    refused(await stranger.request(method, url, json=body), 401, "not_signed_in")


@pytest.mark.parametrize(("method", "path", "body"), ROUTES[3:])
async def test_being_signed_in_is_not_enough(
    locked: Admin, shop: Shop, method: str, path: str, body: Any
) -> None:
    assert (await locked.http.get("auth/me")).json()["site_operator"] is True
    url = f"platform-admin/{path.format(id=shop.id)}"
    refused(await locked.http.request(method, url, json=body), 403, "admin_locked")


async def test_without_both_settings_there_is_no_admin_page(locked: Admin) -> None:
    locked.auth.app.state.settings.platform_admin_code_key = None
    refused(await locked.http.get("platform-admin/lock"), 404, "not_found")
    with pytest.raises(ValidationError, match="go together"):
        Settings(_env_file=None, platform_admin_email="a@example.com")
    with pytest.raises(ValidationError, match="base32"):
        Settings(
            _env_file=None,
            platform_admin_email="a@example.com",
            platform_admin_code_key=SecretStr("not a key!"),
        )


async def test_unlocking_needs_the_password_and_an_unused_code(locked: Admin) -> None:
    wrong = "wrong_password_or_code"
    refused(await locked.unlock(password="not the password"), 403, wrong)
    refused(await locked.unlock(code=totp.code_at(locked.key, locked.step + 50)), 403, wrong)
    refused(await locked.http.get("platform-admin/businesses"), 403, "admin_locked")

    code = locked.code()
    opened = await locked.unlock(code)
    until = datetime.fromisoformat(opened.json()["unlocked_until"])
    assert timedelta(minutes=29) < until - datetime.now(UTC) <= timedelta(minutes=30)
    assert (await locked.http.get("platform-admin/businesses")).status_code == 200

    assert (await locked.http.post("platform-admin/lock")).status_code == 204
    refused(await locked.http.get("platform-admin/businesses"), 403, "admin_locked")
    refused(await locked.unlock(code), 403, wrong)  # the same code again


async def test_guessing_is_stopped(locked: Admin) -> None:
    for _ in range(5):
        refused(await locked.unlock(password="wrong"), 403, "wrong_password_or_code")
    refused(await locked.unlock(), 429, "too_many_attempts")


async def test_it_opens_for_this_browser_only_and_shuts_by_itself(locked: Admin) -> None:
    admin = locked
    email = (await admin.http.get("auth/me")).json()["email"]
    elsewhere = admin.auth.browser()
    assert (await login(elsewhere, email)).status_code == 204
    elsewhere.base_url = "http://localhost/api/v1/"
    assert (await admin.unlock()).status_code == 200
    refused(await elsewhere.get("platform-admin/log"), 403, "admin_locked")

    async with admin.auth.app.state.resources.database.system_session() as session:
        await session.execute(
            update(UserSession)
            .where(UserSession.admin_until.is_not(None))
            .values(admin_until=datetime.now(UTC) - timedelta(seconds=1))
        )
    refused(await admin.http.get("platform-admin/log"), 403, "admin_locked")


async def test_the_list_counts_what_the_business_sees(admin: Admin, shop: Shop) -> None:
    database = admin.auth.app.state.resources.database
    use_model(admin.auth, says("Hello."), says("Hello."), says("Hello."))
    other = await open_shop(admin.auth)
    await ask(other, await new_chat(other), "Hi")
    await other.http.aclose()
    chat = await new_chat(shop)
    for _ in range(2):
        await ask(shop, chat, "Hi")
    line = Line(admin.auth)
    number = new_number()
    await give_number(admin.auth.app.state.resources.database, shop.id, number)
    await finished_call(line, number, 61)
    await line.http.aclose()

    found = await admin.listed(shop)
    assert (found["plan_key"], found["call_minutes"], found["chats"]) == (None, 2, 2)
    now = datetime.now(UTC)
    # Starts that put the month's end, a leap day and "later today" in the way.
    starts = [
        now,
        now - timedelta(minutes=1),
        now - timedelta(days=45),
        now.replace(year=now.year - 1, month=1, day=31),
        now.replace(year=now.year - 1, month=3, day=31, hour=23, minute=59),
        datetime(2024, 2, 29, 12, tzinfo=UTC),
        now.replace(year=now.year - 1, day=min(now.day, 28), hour=23, minute=59, second=59),
        now.replace(year=now.year - 1, day=min(now.day, 28), hour=0, minute=0, second=0),
    ]
    await plans.set_plan(database, tenant_id=UUID(shop.id), plan_key="executive", reason=WHY)
    for start in starts:
        async with database.tenant_session(UUID(shop.id)) as session:
            await session.execute(update(Subscription).values(started_at=start))
        usage = (await shop.get("subscription"))["usage"]
        found = await admin.listed(shop)
        assert found["plan_key"] == "executive"
        assert datetime.fromisoformat(found["period_starts_at"]) == datetime.fromisoformat(
            usage["starts_at"]
        ), start
        assert (found["call_minutes"], found["chats"]) == (usage["call_minutes"], usage["chats"])


async def test_the_list_says_who_pays(auth: Auth, admin: Admin, shop: Shop) -> None:
    async def listed() -> tuple[Any, ...]:
        board = (await admin.http.get("platform-admin/businesses")).json()
        [found] = [b for b in board["businesses"] if b["id"] == shop.id]
        return board["payments"], found["plan_key"], found["plan_status"], found["pays"]

    assert await listed() == ("off", None, None, False)
    provider = auth.app.state.resources.billing = MockBilling()
    for path, body in (("checkout", {"plan": "professional"}), ("refresh", {})):
        assert (await shop.http.post(f"subscription/{path}", json=body)).status_code == 200
    assert await listed() == ("mock", "professional", "active", True)
    [(customer, paid)] = provider.subscriptions.items()
    provider.subscriptions[customer] = replace(paid, status="past_due")
    assert (await shop.http.post("subscription/refresh")).status_code == 200
    assert await listed() == ("mock", "professional", "past_due", True)


async def test_costs_are_this_months_and_by_month(admin: Admin, shop: Shop) -> None:
    today = datetime.now(UTC).date()
    last_month = today.replace(day=1) - timedelta(days=1)
    async with admin.auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        for day, cost in ((today, 700), (last_month, 40), (last_month.replace(day=1), 2)):
            session.add(TenantSpend(tenant_id=UUID(shop.id), day=day, cost_micros=cost))
    assert (await admin.listed(shop))["month_cost_micros"] == 700
    details = await admin.http.post(
        f"platform-admin/businesses/{shop.id}/view", json={"reason": WHY}
    )
    assert details.json()["costs"] == [
        {"month": today.replace(day=1).isoformat(), "cost_micros": 700},
        {"month": last_month.replace(day=1).isoformat(), "cost_micros": 42},
    ]


async def test_opening_a_business_needs_a_reason_and_is_logged(admin: Admin, shop: Shop) -> None:
    number = new_number()
    await give_number(admin.auth.app.state.resources.database, shop.id, number)
    other = await open_shop(admin.auth)
    url = f"platform-admin/businesses/{shop.id}/view"
    refused(await admin.http.post(url, json={"reason": " a  "}), 422, "reason_needed")
    assert (await admin.http.post(url, json={})).status_code == 422
    assert not [e for e in await admin.log() if e["business_id"] == shop.id]

    found = (await admin.http.post(url, json={"reason": f"  {WHY} "})).json()
    owner = (await shop.get("auth/me"))["email"]
    assert [o["email"] for o in found["owners"]] == [owner]
    assert found["numbers"] == [number[-4:]]
    assert number not in str(found)
    [entry] = [e for e in await admin.log() if e["business_id"] == shop.id]
    assert (entry["action"], entry["reason"]) == ("view", WHY)

    nobody = f"platform-admin/businesses/{uuid4()}/view"
    refused(await admin.http.post(nobody, json={"reason": WHY}), 404, "no_such_business")
    await other.http.aclose()


async def test_looking_at_the_list_is_logged(admin: Admin) -> None:
    before = len([e for e in await admin.log() if e["action"] == "list"])
    await admin.http.get("platform-admin/businesses")
    log = await admin.log()
    assert len([e for e in log if e["action"] == "list"]) == before + 1
    assert "unlock" in {e["action"] for e in log}


async def test_setting_a_plan_is_logged_in_both_places(admin: Admin, shop: Shop) -> None:
    url = f"platform-admin/businesses/{shop.id}/plan"
    refused(await admin.http.put(url, json={"plan": "gold", "reason": WHY}), 422, "no_such_plan")
    response = await admin.http.put(url, json={"plan": "premier", "reason": WHY})
    assert response.status_code == 204
    assert (await shop.get("subscription"))["plan"]["name"] == "Premier"
    [entry] = [e for e in await admin.log() if e["business_id"] == shop.id]
    assert (entry["action"], entry["changes"]) == ("set_plan", {"from": None, "to": "premier"})
    me = (await admin.http.get("auth/me")).json()["id"]
    async with admin.auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        audited = await session.scalar(
            select(AuditEntry).where(AuditEntry.action == "subscription.set_plan")
        )
    assert audited is not None
    assert (audited.actor_type, str(audited.actor_id)) == ("platform_admin", me)

    assert (await admin.http.put(url, json={"plan": None, "reason": WHY})).status_code == 204
    assert (await shop.get("subscription"))["plan"] is None


async def test_changing_what_a_plan_includes(admin: Admin, shop: Shop) -> None:
    url = "platform-admin/plans/essential"

    async def put(**changes: Any) -> Any:
        return await admin.http.put(url, json=VALUES | {"reason": WHY} | changes)

    refused(await put(call_minutes=10), 422, "extra_minute")
    refused(await put(extra_minute_cents=35), 422, "extra_minute")
    refused(await put(reason="  no "), 422, "reason_needed")
    for bad in (
        {"price_cents": -1},
        {"chats": 1.5},
        {"daily_ai_limit_micros": 0},
        {"newsletter_emails": -1},
        {"zapier": "yes"},
    ):
        assert (await put(**bad)).status_code == 422
    try:
        figures = {
            "price_cents": 1999,
            "call_minutes": 20,
            "chats": 160,
            "extra_minute_cents": 40,
            "daily_ai_limit_micros": 1_500_000,
            "newsletter_emails": 90,
        }
        assert (await put(**figures)).status_code == 204
        [essential, *_] = (await shop.get("subscription"))["plans"]
        assert (essential["name"], essential["price_cents"], essential["chats"]) == (
            "Essential",
            1999,
            160,
        )
        entry = (await admin.log())[0]
        assert (entry["action"], entry["reason"]) == ("change_plan", WHY)
        assert entry["changes"]["plan"] == "essential"
        assert entry["changes"]["from"] == VALUES
        assert entry["changes"]["to"] == VALUES | figures
    finally:  # plans are shared by every test
        assert (await put()).status_code == 204
    missing = await admin.http.put("platform-admin/plans/gold", json=VALUES | {"reason": WHY})
    refused(missing, 404, "no_such_plan")


@pytest.mark.parametrize("name", EXTRAS)
async def test_each_extra_is_its_own_setting(admin: Admin, name: str) -> None:
    async def stored() -> dict[str, Any]:
        board = (await admin.http.get("platform-admin/businesses")).json()
        [found] = [p for p in board["plans"] if p["key"] == "essential"]
        return {key: found[key] for key in VALUES}

    url = "platform-admin/plans/essential"
    without = {key: value for key, value in VALUES.items() if key != name}
    assert (await admin.http.put(url, json=without | {"reason": WHY})).status_code == 422
    try:
        changed = await admin.http.put(url, json=VALUES | {name: True, "reason": WHY})
        assert changed.status_code == 204, changed.text
        assert await stored() == VALUES | {name: True}
        assert (await admin.log())[1]["changes"]["to"] == VALUES | {name: True}
    finally:
        assert (await admin.http.put(url, json=VALUES | {"reason": WHY})).status_code == 204
    assert await stored() == VALUES


async def test_a_changed_plan_holds_at_once_for_those_on_it(
    auth: Auth, admin: Admin, shop: Shop
) -> None:
    """Everything the business is refused or allowed follows the stored plan."""
    auth.app.state.resources.billing = MockBilling()  # plans are asked for only while on sale
    http, url = admin.http, "platform-admin/plans/essential"
    given = {"plan": "essential", "reason": WHY}
    assert (await http.put(f"platform-admin/businesses/{shop.id}/plan", json=given)).is_success

    async def included() -> dict[str, Any]:
        return {
            "automations": (await shop.get("automations"))["included"],
            "supplies": (await shop.get("supplies"))["included"],
            "newsletters": (await shop.get("newsletters"))["included"],
            "more": (await shop.get("tenants/may-add"))["allowed"],
        }

    idea = {
        "name": "Welcome",
        "trigger": "customer_added",
        "do": {"action": "add_task", "title": "Say hello"},
    }
    nothing = {"automations": False, "supplies": False, "newsletters": False, "more": False}
    assert await included() == nothing
    refused(await shop.http.post("automations", json=idea), 402, "plan_no_automations")
    more = {"automations": True, "supplies": True, "more_businesses": True}
    try:
        body = VALUES | more | {"newsletter_emails": 250, "reason": WHY}
        assert (await http.put(url, json=body)).status_code == 204
        assert await included() == dict.fromkeys(nothing, True)
        assert (await shop.http.post("automations", json=idea)).status_code == 201
        assert "Essential" in (await shop.get("automations"))["plans"]
        assert (await shop.get("newsletters"))["monthly"] == 250
    finally:
        assert (await http.put(url, json=VALUES | {"reason": WHY})).status_code == 204
    assert await included() == nothing
    refused(await shop.http.post("automations", json=idea), 402, "plan_no_automations")


def test_plans_are_named_however_many_there_are() -> None:
    assert plans.named([]) == "no plan at the moment"
    assert plans.named(["Premier"]) == "the Premier plan"
    assert plans.named(["Executive", "Premier"]) == "the Executive and Premier plans"
    assert plans.named(["A", "B", "C"]) == "the A, B and C plans"


async def test_the_database_itself_refuses_a_locked_session(locked: Admin, shop: Shop) -> None:
    database = locked.auth.app.state.resources.database
    async with database.system_session() as session:
        ids = (await session.scalars(select(UserSession.id))).all()
    calls = (
        "SELECT * FROM platform_businesses(:s)",
        "SELECT platform_change_plan(:s, 'essential', 1, 0, 1, NULL, 1, 0, "
        "false, false, false, false, false, false, false, 'no reason')",
    )
    for call in calls:
        for session_id in (ids[-1], uuid4()):
            with pytest.raises(DBAPIError, match="locked"):
                async with database.system_session() as session:
                    await session.execute(text(call), {"s": session_id})


async def test_the_log_cannot_be_changed(admin: Admin) -> None:
    database = admin.auth.app.state.resources.database
    for statement in (
        "UPDATE platform_access_log SET reason = 'x'",
        "DELETE FROM platform_access_log",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with database.system_session() as session:
                await session.execute(text(statement))
    async with database.system_session() as session:
        assert await session.scalar(select(PlatformAccess.id).limit(1))


async def test_the_command_makes_a_usable_key(capsys: pytest.CaptureFixture[str]) -> None:
    assert await command_line.main(["admin-key"]) == 0
    key = capsys.readouterr().out.splitlines()[0].removeprefix("PLATFORM_ADMIN_CODE_KEY: ")
    assert len(totp.decode_key(key)) == 20
