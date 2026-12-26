"""What Resend reports about newsletters: only when signed, once, and with bad lists stopped."""

import asyncio
import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.config import Settings
from app.integrations.ports import BulkEmail
from app.integrations.resend.notices import ResendNotices
from app.models import (
    AuditEntry,
    Customer,
    CustomerContact,
    NewsletterPause,
    NewsletterSend,
    NewsletterSubscription,
    OutboxEvent,
)
from app.services import newsletter_delivery, newsletters
from tests.browser import Auth
from tests.phone import Line
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_newsletters import (
    Provider,
    agree,
    all_of,
    approve,
    change,
    draft,
    line,
    person,
    ready,
    run_batch,
    visitor,
)
from tests.test_platform_admin import WHY, Admin, admin, locked

__all__ = ["admin", "line", "locked", "visitor"]  # fixtures

KEY = b"a key only for tests"
SECRET = "whsec_" + base64.b64encode(KEY).decode()


@pytest.fixture(autouse=True)
def listening(auth: Auth) -> None:
    auth.app.state.resources.mail_notices = ResendNotices(SECRET)


def event(kind: str, labels: Any = None, **data: Any) -> bytes:
    return json.dumps({"type": kind, "data": {"tags": labels or {}, **data}}).encode()


def signature(body: bytes, *, at: int | None = None, key: bytes = KEY) -> dict[str, str]:
    now = str(at if at is not None else int(time.time()))
    signed = hmac.new(key, b"msg_1." + now.encode() + b"." + body, hashlib.sha256).digest()
    return {
        "svix-id": "msg_1",
        "svix-timestamp": now,
        "svix-signature": f"v2,x v1,{base64.b64encode(signed).decode()}",
    }


async def tell(http: AsyncClient, body: bytes, headers: dict[str, str] | None = None) -> Any:
    return await http.post("webhooks/resend", content=body, headers=headers or signature(body))


def body_for(outcome: str, email: BulkEmail) -> bytes:
    if outcome == "complained":
        return event("email.complained", email.labels)
    if outcome == "blocked":
        return event("email.suppressed", email.labels, suppressed={"type": "x"})
    kind = {"type": "Permanent" if outcome == "bounced" else "Transient", "subType": "General"}
    return event("email.bounced", email.labels, bounce=kind)


async def report(http: AsyncClient, outcome: str, *emails: BulkEmail) -> None:
    answers = await asyncio.gather(*(tell(http, body_for(outcome, e)) for e in emails))
    assert {a.status_code for a in answers} == {204}


async def crowd(line: Line, shop: Shop, size: int) -> None:
    """A list of this many, made at once."""
    ids = [uuid4() for _ in range(size)]
    who = {"tenant_id": UUID(shop.id)}
    rows = [(i, f"{i.hex}@example.org") for i in ids]
    await change(line, shop, insert(Customer).values([who | {"id": i} for i in ids]))
    contacts = [who | {"customer_id": i, "kind": "email", "value": e} for i, e in rows]
    await change(line, shop, insert(CustomerContact).values(contacts))
    listed = [
        who | {"email": e, "token": i.hex, "how": "Form", "agreed_at": datetime.now(UTC)}
        for i, e in rows
    ]
    await change(line, shop, insert(NewsletterSubscription).values(listed))


async def sent(line: Line, shop: Shop, size: int) -> tuple[str, list[BulkEmail]]:
    """A newsletter that went to a list of this many."""
    await ready(shop)
    await crowd(line, shop, size)
    return await send_all(line, shop, (await shop.get("newsletters"))["audience"])


async def send_all(line: Line, shop: Shop, people: int) -> tuple[str, list[BulkEmail]]:
    made = await draft(shop)
    response = await approve(shop, made, people)
    assert response.status_code == 200, response.text
    provider = Provider()
    for batch in range((people - 1) // 100 + 1):
        await run_batch(line, shop, made, provider, batch=batch)
    return made, [e for _, emails in provider.batches for e in emails]


async def state_of(shop: Shop, email: str) -> str:
    [found] = await shop.get(f"newsletters/people?q={email}")
    return str(found["state"])


# Who is believed


async def test_only_a_fresh_signed_notice_counts(
    line: Line, shop: Shop, visitor: AsyncClient
) -> None:
    made, [email] = await sent(line, shop, 1)
    body = body_for("bounced", email)
    now = int(time.time())
    for headers in (
        {"x-nothing": "1"},
        signature(body, key=b"another"),
        signature(body, at=now - 600),
        signature(body, at=now + 600),
        signature(body + b" "),
        signature(body) | {"svix-id": "msg_2"},
    ):
        refused(await tell(visitor, body, headers), 403, "invalid_signature")
    refused(await tell(visitor, b"\xff"), 403, "invalid_signature")
    refused(await tell(visitor, b" " * 300_000), 413, "too_large")
    assert (await shop.get(f"newsletters/{made}"))["undelivered"] == 0
    assert (await tell(visitor, body)).status_code == 204
    assert (await shop.get(f"newsletters/{made}"))["undelivered"] == 1


async def test_without_a_secret_there_is_no_such_address(auth: Auth, visitor: AsyncClient) -> None:
    auth.app.state.resources.mail_notices = None
    refused(await tell(visitor, event("email.bounced")), 404, "not_found")
    with pytest.raises(ValidationError, match="must start with whsec_"):
        Settings(_env_file=None, resend_webhook_secret="oops")


async def test_notices_of_other_emails_change_nothing(
    line: Line, shop: Shop, visitor: AsyncClient
) -> None:
    made, [email] = await sent(line, shop, 1)
    gone = {"type": "Permanent", "subType": "General"}
    for body in (
        event("email.delivered", email.labels),
        event("suppression.added"),
        event("email.bounced", bounce=gone),
        event("email.bounced", {"tenant_id": "x", "newsletter_send": "y"}, bounce=gone),
        event("email.bounced", email.labels | {"newsletter_send": str(uuid4())}, bounce=gone),
        event("email.bounced", email.labels | {"tenant_id": str(uuid4())}, bounce=gone),
        body_for("full mailbox", email),
    ):
        assert (await tell(visitor, body)).status_code == 204
    assert (await shop.get(f"newsletters/{made}"))["undelivered"] == 0
    assert await state_of(shop, email.to) == "agreed"


# What happens to the address


@pytest.mark.parametrize("outcome", ["bounced", "blocked"])
async def test_an_address_that_doesnt_work_comes_off_for_good(
    line: Line, shop: Shop, visitor: AsyncClient, outcome: str
) -> None:
    made, [email] = await sent(line, shop, 1)
    for _ in range(2):
        await report(visitor, outcome, email)
    now = await shop.get(f"newsletters/{made}")
    assert (now["sent"], now["undelivered"], now["complained"]) == (1, 1, 0)
    assert await state_of(shop, email.to) == "undeliverable"
    assert (await shop.get("newsletters"))["audience"] == 0
    refused(await agree(shop, email.to, status=409), 409, "undeliverable")
    noted = await all_of(line, shop, AuditEntry, AuditEntry.action == "newsletter.undeliverable")
    assert [(a.actor_type, email.to in str(a.changes)) for a in noted] == [("system", False)]


async def test_a_blocked_address_seen_as_a_bounce_is_not_held_against_the_business(
    line: Line, shop: Shop, visitor: AsyncClient
) -> None:
    _, emails = await sent(line, shop, 10)
    for email in emails:
        kind = {"type": "Permanent", "subType": "Suppressed"}
        body = event("email.bounced", email.labels, bounce=kind)
        assert (await tell(visitor, body)).status_code == 204
    assert (await shop.get("newsletters"))["paused"] is None
    assert set(await all_of(line, shop, NewsletterSend.outcome)) == {"blocked"}


async def test_a_complaint_is_an_unsubscribe_that_only_the_person_can_undo(
    line: Line, shop: Shop, visitor: AsyncClient
) -> None:
    made, [email] = await sent(line, shop, 1)
    await report(visitor, "bounced", email)
    await report(visitor, "complained", email)
    await report(visitor, "bounced", email)
    now = await shop.get(f"newsletters/{made}")
    assert (now["undelivered"], now["complained"]) == (0, 1)
    # The business isn't told who it was: only that they want no more.
    assert await state_of(shop, email.to) == "unsubscribed"
    refused(await agree(shop, email.to, status=409), 409, "unsubscribed")
    assert (await shop.http.post("newsletters/people/remove", json={"email": email.to})).is_success
    token = {"token": (email.unsubscribe_url or "").split("t=")[1]}
    await visitor.post("unsubscribe", json=token | {"subscribed": False})
    assert await all_of(line, shop, NewsletterSubscription.ended_by) == ["complaint"]
    back = await shop.http.post("unsubscribe", json=token | {"subscribed": True})
    assert back.json()["subscribed"] is True
    assert await state_of(shop, email.to) == "agreed"


async def test_whoever_unsubscribed_stays_that_way(
    line: Line, shop: Shop, visitor: AsyncClient
) -> None:
    _, [email] = await sent(line, shop, 1)
    ended = update(NewsletterSubscription).values(
        status="ended", ended_at=datetime.now(UTC), ended_by="customer"
    )
    await change(line, shop, ended)
    await report(visitor, "complained", email)
    assert await all_of(line, shop, NewsletterSubscription.ended_by) == ["customer"]


# Pausing


@pytest.mark.parametrize(
    ("outcome", "size", "few", "reason"),
    [
        ("bounced", 20, 4, "bounces"),  # over the share, but only four
        ("bounced", 150, 6, "bounces"),  # exactly 4%
        ("complained", 20, 1, "complaints"),
    ],
)
async def test_too_many_pause_the_business(
    line: Line, shop: Shop, visitor: AsyncClient, outcome: str, size: int, few: int, reason: str
) -> None:
    _, emails = await sent(line, shop, size)
    await report(visitor, outcome, *emails[:few])
    assert (await shop.get("newsletters"))["paused"] is None
    await report(visitor, outcome, *emails[: few + 3])  # together, and some again
    found = (await shop.get("newsletters"))["paused"]
    assert (found["reason"], found["emails"]) == (reason, size)
    assert few < found["harmed"] <= few + 3
    assert len(await all_of(line, shop, NewsletterPause)) == 1
    refused(await approve(shop, await draft(shop), size - few - 3), 409, "newsletters_paused")


async def test_old_newsletters_arent_counted(line: Line, shop: Shop, visitor: AsyncClient) -> None:
    _, emails = await sent(line, shop, 20)
    before = datetime.now(UTC) - timedelta(days=31)
    await change(line, shop, update(NewsletterSend).values(created_at=before))
    await report(visitor, "bounced", *emails[:10])
    assert (await shop.get("newsletters"))["paused"] is None


async def test_a_pause_stops_the_rest_of_a_newsletter(
    line: Line, shop: Shop, visitor: AsyncClient, owner: AsyncConnection
) -> None:
    await ready(shop)
    await crowd(line, shop, 150)
    newest = await person(shop)
    made = await draft(shop)
    assert (await approve(shop, made, 151)).status_code == 200
    # The rest waits, so that bounces have time to come back, and the newest go first.
    jobs = await waits(owner, made)
    assert jobs[0] < timedelta(seconds=2) and jobs[1] > newsletters.FIRST_WAIT
    provider = Provider()
    await run_batch(line, shop, made, provider)
    [(_, first)] = provider.batches
    assert newest in [e.to for e in first]
    await report(visitor, "bounced", *first[:8])
    await run_batch(line, shop, made, provider, batch=1)
    assert len(provider.batches) == 1
    now = await shop.get(f"newsletters/{made}")
    assert (now["status"], now["sent"], now["stopped"]) == ("sent", 100, 51)


async def waits(owner: AsyncConnection, newsletter: str) -> list[timedelta]:
    rows = await owner.execute(
        select(OutboxEvent.available_at, OutboxEvent.created_at)
        .where(OutboxEvent.payload["newsletter_id"].astext == newsletter)
        .order_by(OutboxEvent.available_at)
    )
    return [due - made for due, made in rows]


async def test_a_notice_waits_for_its_batch_to_be_saved(
    line: Line, shop: Shop, visitor: AsyncClient
) -> None:
    """Otherwise the first bounces would look like all there was."""
    await ready(shop)
    await crowd(line, shop, 100)  # five of a hundred would pause; four never do
    made = await draft(shop)
    assert (await approve(shop, made, 100)).status_code == 200
    telling: list[asyncio.Task[None]] = []

    class Quick(Provider):
        async def send_many(self, emails: Any, **more: Any) -> set[int]:
            for outcome, some in (("bounced", emails[:4]), ("complained", emails[4:5])):
                telling.append(asyncio.create_task(report(visitor, outcome, *some)))
            await asyncio.sleep(0.3)
            assert not any(t.done() for t in telling)
            return await super().send_many(emails, **more)

    await run_batch(line, shop, made, Quick())
    await asyncio.gather(*telling)
    now = await shop.get(f"newsletters/{made}")
    assert (now["sent"], now["undelivered"], now["complained"]) == (100, 4, 1)


async def test_notices_about_two_newsletters_take_turns(
    line: Line, shop: Shop, visitor: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, first = await sent(line, shop, 12)
    _, second = await send_all(line, shop, 12)
    await report(visitor, "bounced", *first[:4])
    look = newsletter_delivery.paused

    async def slowly(session: AsyncSession) -> NewsletterPause | None:
        found = await look(session)
        await asyncio.sleep(0.2)  # long enough for the other to look too
        return found

    monkeypatch.setattr(newsletter_delivery, "paused", slowly)
    # Other people, or the two would take turns over the same person.
    others = [e for e in second if e.to not in {f.to for f in first[:5]}]
    await asyncio.gather(
        report(visitor, "bounced", first[4]), report(visitor, "bounced", *others[:2])
    )
    [pause] = await all_of(line, shop, NewsletterPause)
    assert (pause.emails, pause.harmed) == (24, 5)


async def test_only_the_operator_lifts_a_pause(
    line: Line, shop: Shop, visitor: AsyncClient, admin: Admin
) -> None:
    assert (await admin.listed(shop))["newsletters_paused"] is False
    path = f"platform-admin/businesses/{shop.id}"
    refused(
        await admin.http.post(f"{path}/resume-newsletters", json={"reason": WHY}), 409, "not_paused"
    )
    _, emails = await sent(line, shop, 20)
    await report(visitor, "bounced", *emails[:6])
    assert (await admin.listed(shop))["newsletters_paused"] is True
    board = (await admin.http.get("platform-admin/businesses")).json()
    assert board["newsletter_tracking"] is True
    opened = (await admin.http.post(f"{path}/view", json={"reason": WHY})).json()
    assert opened["newsletter_pause"]["harmed"] in (5, 6)
    assert not any(e.to in str(opened) for e in emails)
    short = await admin.http.post(f"{path}/resume-newsletters", json={"reason": "x"})
    assert short.status_code == 422
    done = await admin.http.post(f"{path}/resume-newsletters", json={"reason": WHY})
    assert done.status_code == 204
    assert (await admin.listed(shop))["newsletters_paused"] is False
    assert [(e["action"], e["reason"]) for e in await admin.log()][1] == ("resume_newsletters", WHY)
    # What was already looked at isn't held against them; what comes next is.
    await report(visitor, "bounced", *emails[6:12])
    assert (await shop.get("newsletters"))["paused"] is None
    _, again = await send_all(line, shop, 8)
    await report(visitor, "bounced", *again[:5])
    assert (await shop.get("newsletters"))["paused"]["emails"] == 8


async def test_a_business_is_not_paused_for_another(
    auth: Auth, line: Line, shop: Shop, visitor: AsyncClient
) -> None:
    other = await open_shop(auth)
    try:
        await sent(line, shop, 20)
        _, theirs = await sent(line, other, 20)
        crossed = [
            BulkEmail(e.to, "", "", "", None, e.labels | {"tenant_id": shop.id}) for e in theirs
        ]
        await report(visitor, "bounced", *crossed)
        assert (await other.get("newsletters"))["paused"] is None
        await report(visitor, "bounced", *theirs[:6])
        assert (await other.get("newsletters"))["paused"] is not None
        assert (await shop.get("newsletters"))["paused"] is None
        assert (await shop.get("newsletters"))["audience"] == 20
        await set_membership(line.database, other, role="member")
        assert (await other.http.get("newsletters")).status_code == 403
    finally:
        await other.http.aclose()


async def test_there_is_one_pause_at_a_time(line: Line, shop: Shop) -> None:
    pause = insert(NewsletterPause).values(
        tenant_id=UUID(shop.id), reason="bounces", emails=9, harmed=6
    )
    await change(line, shop, pause)
    with pytest.raises(IntegrityError):
        await change(line, shop, pause)


def test_limits_stay_within_what_resend_asks() -> None:
    assert newsletter_delivery.BOUNCES.share <= 0.04
