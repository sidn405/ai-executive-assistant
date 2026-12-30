"""Who may use each endpoint. Every one is tried signed out, as another business, and as each
lower role, with a request that is otherwise valid.

A new endpoint fails `test_every_endpoint_is_listed` until it is given a line here: that is a
decision about security, so make it on purpose.
"""

import inspect
import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select, text, update

from app.auth.rate_limit import RateLimiter
from app.database import Database
from app.integrations.mock.billing import MockBilling
from app.integrations.mock.books import MockBooks
from app.integrations.mock.card_payments import MockCardPayments
from app.models import (
    Base,
    Customer,
    Membership,
    OutboundCall,
    UserSession,
)
from tests.browser import Auth
from tests.demo import open_demo
from tests.phone import Line
from tests.shop import Shop, sign_up
from tests.test_leaving import cards, fill, line
from tests.test_payments import provider, subscribe
from tests.test_quickbooks import books
from tests.test_zapier import There, there

__all__ = ["books", "cards", "line", "provider", "there"]

# "module: functions" in app/api. The least role that may use each.
OWNER = """
answering: get_rules update_rules
assistant: get_permissions set_permissions
automations: create_automation delete_automation update_automation
calendars: get_connections connect_apple connect_practice disconnect list_calendars
calendars: choose_calendars start_sign_in sync_now
emails: set_rule
integrations: disconnect_quickbooks start_quickbooks disconnect_zapier make_zapier_key
leaving: delete_business download keep_business
newsletters: send_newsletter
numbers: pick_number search_numbers get_offer
outbound_calls: set_calling_rules approve_outbound_call
owner_line: remove_line get_line save_line
payments: set_enabled connect
people: invite take_back remove change_role
setup: get_setup choose
subscription: change_plan set_extra_minutes_cap portal upgrade_cost cancel start_checkout resume
supplies: approve_order
"""
ADMIN = """
appointments: list_appointments create_appointment free_times get_settings save_settings
appointments: update_appointment cancel decide
assistant: update_assistant
automations: list_automations list_runs
business: update_profile
catalog: create_faq delete_faq update_faq create_service delete_service update_service
customers: list_customers create_customer get_customer update_customer add_contact remove_contact
customers: merge list_notes add_note delete_note
documents: list_documents create_document get_settings save_settings remove_logo get_logo set_logo
documents: delete_document get_document update_document close invoice_from_quote issue pdf send
emails: list_emails write_email get_rules get_email edit_email discard_email send_email
integrations: get_integrations send_to_quickbooks
knowledge: list_documents upload delete update download passages search
leads: list_leads create_lead get_lead update_lead
newsletters: list_newsletters create_newsletter list_people record_agreed remove_person
newsletters: delete_newsletter get_newsletter save_newsletter flyer_pdf remove_picture set_picture
newsletters: preview send_test suggest
numbers: list_numbers
outbound_calls: list_outbound_calls prepare_outbound_call list_call_people record_agreed_to_calls
outbound_calls: remove_from_calls list_call_subjects cancel_outbound_call
payments: invoice_payments get_online_payments refresh
people: get_team
records: list_approvals decide list_calls get_call settle_caller_name
subscription: get_subscription refresh
supplies: list_supplies add_supply delete_supply change_supply list_orders create_order
supplies: change_order discard_order add_supplier delete_supplier change_supplier
tasks: list_tasks create_task delete_task update_task
"""
MEMBER = """
assistant: get_assistant
business: get_profile
catalog: list_faqs list_services
conversations: list_conversations create_conversation get_messages send_message
dashboard: get_summary
people: leave
"""
# About the person, or a business that the rest of the request names and that is checked there.
SIGNED_IN = """
auth: agree_to_terms change_email change_password logout me sessions revoke_session two_step
auth: confirm_two_step turn_off_two_step replace_recovery_codes start_two_step
business: industry_templates create_business create_demo_business may_add_business
calendars: finish_sign_in
integrations: finish_quickbooks
leaving: delete_account
people: accept
"""
OPERATOR = """
platform_admin: businesses set_plan reinstate resume_newsletters suspend view get_lock lock
platform_admin: access_log change_plan unlock
"""
ZAPIER = "zapier: add_customer add_hook remove_hook add_lead me samples add_task"
# Trusted by the provider's signature.
PROVIDERS = """
resend: notice
stripe: notice account_notice
twilio: conversation_ended transfer_ended message_by_speech outbound_ended customer_answered
twilio: owner_pin live_call incoming_call
"""
# Nothing here answers with anything a business holds, except through a secret link.
PUBLIC = """
auth: confirm_new_email forgot_password login register resend_verification reset_password
auth: verify_email
dev_outbox: outbox
health: live ready working
newsletters: newsletter_file change_subscription unsubscribe_page unsubscribe_at_once
newsletters: view_subscription
payments: start_payment view_bill
people: accept_as_new look
site: get_site get_page
"""


def names(lines: str) -> set[str]:
    return {
        f"{module}.{name}"
        for module, _, rest in (line.partition(":") for line in lines.strip().splitlines())
        for name in rest.split()
    }


BUSINESS = {"owner": names(OWNER), "admin": names(ADMIN), "member": names(MEMBER)}
OTHERS = {
    "signed in": names(SIGNED_IN),
    "operator": names(OPERATOR),
    "zapier": names(ZAPIER),
    "provider": names(PROVIDERS),
    "public": names(PUBLIC),
}


@dataclass(frozen=True)
class Endpoint:
    name: str
    method: str
    path: str


def endpoints(app: FastAPI) -> list[Endpoint]:
    def walk(routes: Any, before: str) -> Iterator[Endpoint]:
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is not None:
                yield from walk(inner.routes, before + route.include_context.prefix)
            elif module := inspect.getmodule(getattr(route, "endpoint", None)):
                if module.__name__.startswith("app.api."):
                    name = f"{module.__name__.rpartition('.')[2]}.{route.endpoint.__name__}"
                    for method in getattr(route, "methods", None) or ["WEBSOCKET"]:
                        yield Endpoint(name, method, before + route.path)

    return list(walk(app.routes, ""))


def test_every_endpoint_is_listed(app: FastAPI) -> None:
    listed = [*BUSINESS.values(), *OTHERS.values()]
    assert sum(map(len, listed)) == len(set().union(*listed)), "listed twice"
    found = endpoints(app)
    assert len(found) > 230  # or the walk above no longer finds them
    assert {e.name for e in found} == set().union(*listed)


# ----- Valid requests -----

PICTURE = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
VALUES: dict[str, Any] = {
    "email": "someone@example.org",
    "emails": ["someone@example.org"],
    "apple_id": "someone@example.org",
    "app_password": "abcd-efgh-ijkl-mnop",
    "password": "correct horse battery",
    "code": "123456",
    "token": "x" * 40,
    "phone": "+13125550142",
    "number": "+13125550199",  # agreed to calls, in tests/everything.py
    "e164": "+13125550142",
    "pin": "480913",
    "timezone": "America/Chicago",
    "industry_key": "cleaning",
    "starts_at": "2027-03-01T15:00:00Z",
    "value": "+13125550142",
    "data": PICTURE,
    "filename": "notes.txt",
    "area_code": "312",
    "target_url": "https://hooks.zapier.com/hooks/x",
    "permissions": {},
    "order_by": "online",
    "price_type": "quote_only",
}
PREPARES = {
    "trigger": "schedule",
    "schedule": {"every": "day", "at": "09:00"},
    "do": {
        "action": "prepare_document",
        "kind": "quote",
        "lines": [{"service_id": "THEIR SERVICE", "quantity": "1"}],
    },
}
CHANGES: dict[str, dict[str, Any]] = {  # where the schema can't say what makes sense
    "automations.create_automation": PREPARES,
    "automations.update_automation": PREPARES,
    "outbound_calls.set_calling_rules": {"starts_at": "09:00", "ends_at": "17:00"},
    "supplies.add_supplier": {"website": "https://example.com"},
    "supplies.change_supplier": {"website": "https://example.com"},
}
PATHS = {"provider": "google", "step": "voice", "page": "terms", "which": "logo", "key": "premier"}
TABLES = {  # a name in a path or a body: whose id it is
    "appointment": "appointments",
    "approval": "approval_requests",
    "automation": "automations",
    "business": "tenants",
    "call": "calls",
    "connection": "calendar_connections",
    "contact": "customer_contacts",
    "conversation": "conversations",
    "customer": "customers",
    "document": "billing_documents",
    "email": "email_messages",
    "faq": "faqs",
    "hook": "zapier_hooks",
    "invitation": "invitations",
    "lead": "leads",
    "newsletter": "newsletters",
    "note": "customer_notes",
    "order": "supply_orders",
    "other": "customers",
    "quote": "billing_documents",
    "invoice": "billing_documents",
    "service": "services",
    "session": "user_sessions",
    "supplier": "suppliers",
    "supply": "supplies",
    "task": "tasks",
    "user": "users",
}


class Requests:
    """Makes a valid request for an endpoint from the app's own description of it, naming the
    victim's records wherever it can name one."""

    def __init__(self, app: FastAPI, ids: dict[str, UUID]) -> None:
        self.schema, self.ids = app.openapi(), ids

    def id_of(self, name: str, path: str, ids: dict[str, UUID]) -> str:
        """Of the record this name stands for in a request to this path."""
        table = TABLES[name.removesuffix("_id")]
        if "/knowledge/" in path:
            table = "knowledge_documents"
        elif "/outbound-calls/" in path and name == "call_id":
            table = "outbound_calls"
        return str(ids["another customer" if name == "other_id" else table])

    def value(self, name: str, schema: dict[str, Any], path: str) -> Any:
        if "$ref" in schema:
            schema = self.schema["components"]["schemas"][schema["$ref"].rpartition("/")[2]]
        for kind in schema.get("anyOf", []):
            if kind.get("type") != "null":
                return self.value(name, kind, path)
        if schema.get("format") == "uuid":
            return self.id_of(name, path, self.ids)
        if "const" in schema:
            return schema["const"]
        if name in VALUES:
            return VALUES[name]
        if "enum" in schema:
            return schema["enum"][0]
        if "properties" in schema:
            needed = schema.get("required", [])
            return {
                key: self.value(key, inner, path)
                for key, inner in schema["properties"].items()
                if key in needed or "uuid" in str(inner)
            }
        if schema.get("type") == "array":
            return [self.value(name, schema["items"], path)]
        by_type = {"integer": int(schema.get("minimum", 1)), "boolean": True, "number": 1}
        return by_type.get(schema.get("type", ""), "Something")

    def make(
        self, endpoint: Endpoint, business: str, in_path: dict[str, UUID] | None = None
    ) -> tuple[str, dict[str, str], Any]:
        """`in_path`: whose records the address names, if not the victim's."""
        described = self.schema["paths"].get(endpoint.path, {}).get(endpoint.method.lower(), {})
        path, query = endpoint.path, {}
        for parameter in described.get("parameters", []):
            name, schema = parameter["name"], parameter["schema"]
            if parameter["in"] == "path":
                if schema.get("format") == "uuid":
                    value = self.id_of(name, endpoint.path, in_path or self.ids)
                else:
                    value = PATHS.get(name) or str(self.value(name, schema, endpoint.path))
                path = path.replace(f"{{{name}}}", value)
            elif parameter["in"] == "query" and name == "business":
                query[name] = business
            elif parameter["in"] == "query" and (
                parameter.get("required") or "uuid" in str(schema)
            ):
                query[name] = str(self.value(name, schema, endpoint.path))
        body = None
        if "requestBody" in described:
            schema = described["requestBody"]["content"]["application/json"]["schema"]
            body = self.value("", schema, endpoint.path) | CHANGES.get(endpoint.name, {})
            service = str(self.ids["services"])
            body = json.loads(json.dumps(body).replace("THEIR SERVICE", service))
        return path.removeprefix("/api/v1/"), query, body

    async def send(
        self,
        http: AsyncClient,
        endpoint: Endpoint,
        business: str,
        in_path: dict[str, UUID] | None = None,
    ) -> Response:
        path, query, body = self.make(endpoint, business, in_path)
        return await http.request(
            endpoint.method, path, params=query, json=body, headers={"X-Tenant-Id": business}
        )


async def ids_of(database: Database, business: str) -> dict[str, UUID]:
    """One record of each kind that the business has."""
    ids = {"tenants": UUID(business)}
    async with database.tenant_session(UUID(business)) as session:
        for name in set(TABLES.values()) | {"knowledge_documents", "outbound_calls"}:
            table = Base.metadata.tables[name]
            if "tenant_id" in table.c:
                found = (await session.scalars(select(table.c.id).order_by(table.c.id))).all()
                assert found, name
                ids[name] = found[0]
                if name == "customers":
                    ids["another customer"] = found[1]
        ids["users"] = (await session.scalars(select(Membership.user_id))).one()
    async with database.system_session() as session:
        sessions = select(UserSession.id).where(UserSession.user_id == ids["users"])
        ids["user_sessions"] = (await session.scalars(sessions.limit(1))).one()
    return ids


# ----- The victim -----


@dataclass
class Victim:
    auth: Auth
    shop: Shop
    requests: Requests
    secret: str  # words that only this business's records hold

    async def everything(self) -> dict[str, list[str]]:
        """Every record of the business, to see that none was changed, added or removed."""
        found = {}
        async with self.auth.app.state.resources.database.tenant_session(
            UUID(self.shop.id)
        ) as session:
            for table in Base.metadata.sorted_tables:
                if "tenant_id" in table.c and table.name != "outbox_events":
                    rows = await session.execute(
                        text(f"SELECT t::text FROM {table.name} t")  # noqa: S608 - our own names
                    )
                    found[table.name] = sorted(rows.scalars())
        return found


@pytest.fixture
async def victim(
    auth: Auth,
    line: Line,
    cards: MockCardPayments,
    books: MockBooks,
    there: There,
    provider: MockBilling,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Victim]:
    async def no_limit(*_: Any) -> None: ...

    auth.app.state.resources.outbound = True
    shop = await open_demo(auth)
    await subscribe(shop, "premier")
    await fill(auth, shop, line)
    monkeypatch.setattr(RateLimiter, "hit", no_limit)
    secret = f"SECRET{uuid4().hex}"
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Customer).values(display_name=secret))
    ids = await ids_of(line.database, shop.id)
    yield Victim(auth, shop, Requests(auth.app, ids), secret)
    await shop.http.aclose()


# A list filtered by an id that isn't theirs.
NOTHING: tuple[Any, ...] = ([], {"items": [], "next_cursor": None})


def problem(endpoint: Endpoint, answer: Response) -> str:
    return f"{endpoint.name}: {answer.status_code} {answer.text[:160]}"


async def test_signed_out_nothing_opens(victim: Victim) -> None:
    before, wrong = await victim.everything(), []
    async with victim.auth.browser() as http:
        http.base_url = "http://localhost/api/v1/"
        for endpoint in endpoints(victim.auth.app):
            if endpoint.name in OTHERS["public"] or endpoint.method == "WEBSOCKET":
                continue
            answer = await victim.requests.send(http, endpoint, victim.shop.id)
            allowed = {403, 404, 409} if endpoint.name in OTHERS["provider"] else {401}
            if answer.status_code not in allowed or victim.secret in answer.text:
                wrong.append(problem(endpoint, answer))
    assert wrong == []
    assert await victim.everything() == before


async def test_another_website_can_change_nothing(victim: Victim) -> None:
    """The owner's own browser, sent by a page of someone else's."""
    before, wrong = await victim.everything(), []
    own_check = OTHERS["provider"] | OTHERS["zapier"] | {"newsletters.unsubscribe_at_once"}
    for headers in ({"Origin": "https://evil.example"}, {"X-Requested-With": ""}):
        for endpoint in endpoints(victim.auth.app):
            if endpoint.method in ("GET", "WEBSOCKET") or endpoint.name in own_check:
                continue
            path, query, body = victim.requests.make(endpoint, victim.shop.id)
            answer = await victim.shop.http.request(
                endpoint.method, path, params=query, json=body, headers=headers
            )
            if (answer.status_code, answer.json().get("code")) != (403, "cross_site_request"):
                wrong.append(problem(endpoint, answer))
    assert wrong == []
    assert await victim.everything() == before


async def test_another_business_is_as_good_as_not_there(victim: Victim) -> None:
    before, wrong = await victim.everything(), []
    http = await sign_up(victim.auth)
    for endpoint in endpoints(victim.auth.app):
        if endpoint.name in set().union(*BUSINESS.values()):
            answer = await victim.requests.send(http, endpoint, victim.shop.id)
            if (answer.status_code, answer.json().get("code")) != (404, "business_not_found"):
                wrong.append(problem(endpoint, answer))
    await http.aclose()
    assert wrong == []
    assert await victim.everything() == before


async def test_another_businesss_records_cant_be_named_from_ones_own(
    victim: Victim, line: Line
) -> None:
    """An owner with every feature, who has learned the ids of the victim's records. Tried in the
    address, and then in the rest of the request with the thief's own record in the address."""
    before, wrong, tried = await victim.everything(), [], [0, 0]
    thief = await open_demo(victim.auth)
    await subscribe(thief, "premier")
    await fill(victim.auth, thief, line)
    own = await ids_of(line.database, thief.id)
    async with line.database.tenant_session(UUID(thief.id)) as session:
        await session.execute(update(OutboundCall).values(status="cancelled"))  # in the way
    mine = Requests(victim.auth.app, own)
    for endpoint in endpoints(victim.auth.app):  # kinds that the rest of the request suits
        if endpoint.name in ("documents.create_document", "automations.create_automation"):
            answer = await mine.send(thief.http, endpoint, thief.id)
            assert answer.status_code == 201, answer.text
            table = TABLES[endpoint.name.rpartition("_")[2]]
            own[table] = UUID(answer.json()["id"])
    theirs = {str(i) for i in victim.requests.ids.values()}
    for turn, in_path in enumerate((None, own)):
        for endpoint in endpoints(victim.auth.app):
            if endpoint.name not in set().union(*BUSINESS.values()) | {"auth.revoke_session"}:
                continue
            asked = str(victim.requests.make(endpoint, thief.id, in_path))
            if not any(i in asked for i in theirs):
                continue
            tried[turn] += 1
            answer = await victim.requests.send(thief.http, endpoint, thief.id, in_path)
            found = answer.status_code != 404 and answer.json() not in NOTHING
            if endpoint.name == "outbound_calls.prepare_outbound_call":
                # Neither the customer nor the number is there to find.
                found = answer.json().get("code") != "call_number_moved"
            if endpoint.name == "supplies.change_order" and turn == 1:
                # Lines may be typed in, so an item that isn't theirs is only words.
                found = any(i in answer.text for i in theirs)
            if found or victim.secret in answer.text:
                wrong.append(f"{turn} {problem(endpoint, answer)}")
    contact = {"kind": "phone", "value": VALUES["number"]}
    await thief.http.post(f"customers/{own['customers']}/contacts", json=contact)
    for purpose, name, code in (
        ("appointment", "appointment_id", "call_appointment_gone"),
        ("invoice", "document_id", "call_invoice_settled"),
    ):
        table = TABLES[name.removesuffix("_id")]
        answer = await thief.http.post(
            "outbound-calls",
            json={
                "customer_id": str(own["customers"]),
                "number": VALUES["number"],
                "purpose": purpose,
                "not_selling": True,
                name: str(victim.requests.ids[table]),
            },
        )
        if answer.json().get("code") != code:
            wrong.append(f"a call about their {name}: {answer.text}")
    await thief.http.aclose()
    assert wrong == []
    assert tried[0] > 70 and tried[1] > 10
    assert await victim.everything() == before
    assert (await victim.shop.http.get("auth/me")).status_code == 200  # not signed out


@pytest.mark.parametrize("role", ["member", "admin"])
async def test_a_lower_role_is_refused_what_needs_a_higher_one(victim: Victim, role: str) -> None:
    http = await sign_up(victim.auth)
    user_id = UUID((await http.get("auth/me")).json()["id"])
    database = victim.auth.app.state.resources.database
    async with database.tenant_session(UUID(victim.shop.id)) as session:
        session.add(Membership(tenant_id=UUID(victim.shop.id), user_id=user_id, role=role))
    before, wrong = await victim.everything(), []
    refused = BUSINESS["owner"] | (BUSINESS["admin"] if role == "member" else set())
    for endpoint in endpoints(victim.auth.app):
        if endpoint.name in refused:
            answer = await victim.requests.send(http, endpoint, victim.shop.id)
            if (answer.status_code, answer.json().get("code")) != (403, "not_allowed"):
                wrong.append(problem(endpoint, answer))
    assert wrong == []
    assert await victim.everything() == before
    # And the list above isn't stricter than the app.
    for endpoint in endpoints(victim.auth.app):
        listed = endpoint.name in set().union(*BUSINESS.values()) - refused
        if listed and endpoint.method == "GET":
            answer = await victim.requests.send(http, endpoint, victim.shop.id)
            if answer.status_code in (401, 403, 422, 500):
                wrong.append(problem(endpoint, answer))
    await http.aclose()
    assert wrong == []


async def test_only_the_operator_reaches_the_admin_page(victim: Victim) -> None:
    before, wrong = await victim.everything(), []
    for endpoint in endpoints(victim.auth.app):
        if endpoint.name in OTHERS["operator"]:
            answer = await victim.requests.send(victim.shop.http, endpoint, victim.shop.id)
            if answer.status_code != 404:
                wrong.append(problem(endpoint, answer))
    assert wrong == []
    assert await victim.everything() == before
    async with victim.auth.app.state.resources.database.system_session() as session:
        assert await session.scalar(select(func.count()).select_from(text("plans"))) == 4
