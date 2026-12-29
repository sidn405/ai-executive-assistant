"""Inviting colleagues, their roles, and removing them, against the real API."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.auth.tenancy import Access
from app.config import TERMS_VERSION
from app.database import Database
from app.integrations.mock.billing import MockBilling
from app.models import Invitation, Membership, Task
from app.services import people, plans, tasks
from tests.browser import NEW_PASSWORD, PASSWORD, Auth, login, new_email, register
from tests.shop import Shop, open_shop, refused, set_membership, sign_up


async def invite(shop: Shop, email: str, role: str = "admin") -> None:
    response = await shop.http.post("team/invitations", json={"email": email, "role": role})
    assert response.status_code == 204, response.text


async def link(auth: Auth, email: str) -> str:
    match = re.search(r"/invitation#(\S+)", (await auth.emails(email))[-1]["text"])
    assert match
    return match[1]


async def join(auth: Auth, shop: Shop, role: str = "admin") -> tuple[AsyncClient, str, str]:
    """A colleague with a new account: their browser with the business selected, id and email."""
    email = new_email()
    await invite(shop, email, role)
    http = auth.browser()
    http.base_url = "http://localhost/api/v1/"
    body = {
        "token": await link(auth, email),
        "full_name": "New Colleague",
        "password": PASSWORD,
        "terms_version": TERMS_VERSION,
    }
    response = await http.post("invitations/accept-as-new", json=body)
    assert response.status_code == 200, response.text
    assert response.json() == {"business_id": shop.id}
    http.headers["X-Tenant-Id"] = shop.id
    me = (await http.get("auth/me")).json()
    return http, me["id"], email


async def team(shop: Shop) -> Any:
    return await shop.get("team")


async def test_someone_new_joins_from_the_email(auth: Auth, shop: Shop) -> None:
    email = new_email()
    await invite(shop, email, "member")
    waiting = (await team(shop))["invitations"]
    assert [(i["email"], i["role"], i["expired"]) for i in waiting] == [(email, "member", False)]

    visitor = auth.browser()
    visitor.base_url = "http://localhost/api/v1/"
    token = await link(auth, email)
    offer = await visitor.post("invitations/look", json={"token": token})
    assert offer.json() == {
        "business_name": "Example Co",
        "email": email,
        "role": "member",
        "has_account": False,
    }
    body = {
        "token": token,
        "full_name": "New Colleague",
        "password": PASSWORD,
        "terms_version": TERMS_VERSION,
    }
    assert (await visitor.post("invitations/accept-as-new", json=body)).status_code == 200
    me = (await visitor.get("auth/me")).json()
    assert [(b["id"], b["role"]) for b in me["businesses"]] == [(shop.id, "member")]
    refused(await visitor.post("invitations/accept-as-new", json=body), 400, "invalid_link")

    now = await team(shop)
    assert now["invitations"] == []
    assert [(p["role"], p["you"]) for p in now["people"]] == [("owner", True), ("member", False)]


async def test_someone_with_an_account_joins_only_as_themselves(auth: Auth, shop: Shop) -> None:
    email = new_email()
    await invite(shop, email)
    token = {"token": await link(auth, email)}
    other = await sign_up(auth)
    refused(await other.post("invitations/accept", json=token), 403, "other_account")

    invited = auth.browser()
    await auth.verified(invited, email)
    invited.base_url = "http://localhost/api/v1/"
    token = {"token": await _again(auth, shop, email)}
    assert (await other.post("invitations/look", json=token)).json()["has_account"] is True
    body = token | {
        "full_name": "Impostor",
        "password": NEW_PASSWORD,
        "terms_version": TERMS_VERSION,
    }
    refused(await other.post("invitations/accept-as-new", json=body), 409, "has_account")
    assert (await login(auth.browser(), email)).status_code == 204  # their password is unchanged
    assert (await invited.post("invitations/accept", json=token)).json() == {"business_id": shop.id}


async def _again(auth: Auth, shop: Shop, email: str) -> str:
    await invite(shop, email)
    return await link(auth, email)


async def test_an_unconfirmed_account_made_by_someone_else_is_taken_over(
    auth: Auth, shop: Shop
) -> None:
    email, squatter = new_email(), auth.browser()
    await register(squatter, email, "a squatter's password")
    await auth.emails(email)
    await invite(shop, email)
    http = auth.browser()
    http.base_url = "http://localhost/api/v1/"
    token = await link(auth, email)
    body = {
        "token": token,
        "full_name": "Real Person",
        "password": PASSWORD,
        "terms_version": TERMS_VERSION,
    }
    assert (await http.post("invitations/accept-as-new", json=body)).status_code == 200
    assert (await login(squatter, email, "a squatter's password")).status_code == 401
    assert (await http.get("auth/me")).json()["full_name"] == "Real Person"


async def test_sending_again_ends_the_earlier_link(auth: Auth, shop: Shop) -> None:
    email = new_email()
    await invite(shop, email)
    first = await link(auth, email)
    look = "invitations/look"
    await invite(shop, email)  # at once, not only when the new email leaves
    refused(await shop.http.post(look, json={"token": first}), 400, "invalid_link")
    second = await link(auth, email)
    refused(await shop.http.post(look, json={"token": first}), 400, "invalid_link")
    assert (await shop.http.post(look, json={"token": second})).status_code == 200
    assert len((await team(shop))["invitations"]) == 1


async def test_a_link_taken_back_expired_or_made_up_does_nothing(
    auth: Auth, shop: Shop, database: Database
) -> None:
    email, late = new_email(), new_email()
    await invite(shop, email)
    token = await link(auth, email)
    invitation = (await team(shop))["invitations"][0]["id"]
    assert (await shop.http.delete(f"team/invitations/{invitation}")).status_code == 204
    refused(await shop.http.delete(f"team/invitations/{invitation}"), 404, "not_found")
    await invite(shop, late)
    old = await link(auth, late)
    async with database.tenant_session(UUID(shop.id)) as session:
        past = datetime.now(UTC) - timedelta(seconds=1)
        await session.execute(update(Invitation).values(expires_at=past))
    assert (await team(shop))["invitations"][0]["expired"] is True
    elsewhere = await open_shop(auth)
    moved = elsewhere.id.replace("-", "") + old[32:]  # another business's id in front
    for bad in (token, old, moved, "x" * 75, UUID(shop.id).hex + "é" * 43):
        refused(await shop.http.post("invitations/look", json={"token": bad}), 400, "invalid_link")
        body = {
            "token": bad,
            "full_name": "Nobody",
            "password": PASSWORD,
            "terms_version": TERMS_VERSION,
        }
        refused(
            await auth.browser().post(
                "http://localhost/api/v1/invitations/accept-as-new", json=body
            ),
            400,
            "invalid_link",
        )


async def test_someone_removed_loses_access_at_once_on_every_device(auth: Auth, shop: Shop) -> None:
    http, user_id, email = await join(auth, shop)
    phone = auth.browser()
    await login(phone, email)
    phone.base_url = "http://localhost/api/v1/"
    phone.headers["X-Tenant-Id"] = shop.id
    for device in (http, phone):
        assert (await device.get("customers")).status_code == 200
    assert (await shop.http.delete(f"team/{user_id}")).status_code == 204
    for device in (http, phone):
        for path in ("customers", "business-profile", "dashboard/summary", "team"):
            refused(await device.get(path), 404, "business_not_found")
        assert (await device.get("auth/me")).json()["businesses"] == []
    refused(await shop.http.delete(f"team/{user_id}"), 404, "not_found")


async def test_only_owners_change_anything(auth: Auth, shop: Shop) -> None:
    admin, admin_id, _ = await join(auth, shop, "admin")
    member, member_id, _ = await join(auth, shop, "member")
    assert (await admin.get("team")).status_code == 200
    refused(await member.get("team"), 403, "not_allowed")  # addresses are for owners and admins
    for http in (admin, member):
        body = {"email": new_email(), "role": "admin"}
        refused(await http.post("team/invitations", json=body), 403, "not_allowed")
        refused(await http.delete(f"team/{admin_id}"), 403, "not_allowed")
        own = f"team/{admin_id if http is admin else member_id}"
        refused(await http.patch(own, json={"role": "owner"}), 403, "not_allowed")
    owner_invitation = {"email": new_email(), "role": "owner"}
    refused(
        await shop.http.post("team/invitations", json=owner_invitation), 422, "validation_failed"
    )


async def test_another_businesss_people_are_out_of_reach(auth: Auth, shop: Shop) -> None:
    other = await open_shop(auth)
    _, user_id, _ = await join(auth, other)
    await invite(other, new_email())
    invitation = (await team(other))["invitations"][0]["id"]
    refused(await shop.http.delete(f"team/{user_id}"), 404, "not_found")
    refused(await shop.http.patch(f"team/{user_id}", json={"role": "member"}), 404, "not_found")
    refused(await shop.http.delete(f"team/invitations/{invitation}"), 404, "not_found")
    assert len((await team(other))["people"]) == 2


async def test_roles_change_and_an_owner_always_remains(auth: Auth, shop: Shop) -> None:
    _, user_id, _ = await join(auth, shop, "member")
    me = next(p["user_id"] for p in (await team(shop))["people"] if p["you"])
    refused(await shop.http.patch(f"team/{me}", json={"role": "admin"}), 409, "last_owner")
    refused(await shop.http.delete(f"team/{me}"), 409, "last_owner")
    refused(await shop.http.post("team/leave"), 409, "last_owner")

    assert (await shop.http.patch(f"team/{user_id}", json={"role": "owner"})).status_code == 204


async def test_two_owners_removing_each_other_leaves_one(
    auth: Auth, shop: Shop, database: Database
) -> None:
    http, user_id, _ = await join(auth, shop)
    assert (await shop.http.patch(f"team/{user_id}", json={"role": "owner"})).status_code == 204
    me = next(p["user_id"] for p in (await team(shop))["people"] if p["you"])
    async with database.tenant_session(UUID(shop.id), user_id=UUID(me)) as session:
        access = Access(session, UUID(shop.id), UUID(me), None, "owner")
        await people.remove(access, UUID(user_id))  # not saved yet
        other = asyncio.create_task(http.delete(f"team/{me}"))
        await asyncio.sleep(0.5)
        assert not other.done()  # it waits its turn
    refused(await other, 409, "last_owner")
    assert [p["user_id"] for p in (await team(shop))["people"]] == [me]


async def test_anyone_can_leave(auth: Auth, shop: Shop) -> None:
    http, _, _ = await join(auth, shop, "member")
    assert (await http.post("team/leave")).status_code == 204
    refused(await http.get("business-profile"), 404, "business_not_found")


async def test_someone_already_here_isnt_invited(auth: Auth, shop: Shop) -> None:
    _, _, email = await join(auth, shop)
    body = {"email": email.upper(), "role": "member"}
    refused(await shop.http.post("team/invitations", json=body), 409, "already_here")


async def test_emails_stop_for_someone_who_left(auth: Auth, shop: Shop, database: Database) -> None:
    """A reminder of a task they made goes to the owner instead."""
    http, user_id, email = await join(auth, shop)
    owner_email = (await shop.http.get("auth/me")).json()["email"]
    due = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    made = await http.post("tasks", json={"title": "Order keys", "due_at": due, "remind_at": due})
    assert made.status_code == 201, made.text
    before = len(await auth.emails(email))
    task_id = UUID(made.json()["id"])
    async with database.tenant_session(UUID(shop.id)) as session:
        remind_at = (await session.get_one(Task, task_id)).remind_at
    assert remind_at
    resources = auth.app.state.resources
    sent: list[str] = []

    class Mailer:
        async def send(self, *, to: str, **_: Any) -> None:
            sent.append(to)

    async def remind() -> list[str]:
        sent.clear()
        async with database.tenant_session(UUID(shop.id)) as session:
            await session.execute(update(Task).values(reminded_at=None))  # each is sent once
        await tasks.send_reminder(
            resources.database, Mailer(), "http://localhost", UUID(shop.id), task_id, remind_at
        )
        return list(sent)

    async def switch(status: str) -> None:
        async with database.tenant_session(UUID(shop.id)) as session:
            await session.execute(
                update(Membership).where(Membership.user_id == UUID(user_id)).values(status=status)
            )

    assert await remind() == [email]
    await switch("disabled")
    assert await remind() == [owner_email]
    await switch("active")
    await shop.http.delete(f"team/{user_id}")
    assert await remind() == [owner_email]
    assert len(await auth.emails(email)) == before


async def test_the_name_in_the_email_cant_carry_a_link(
    auth: Auth, shop: Shop, owner: AsyncConnection
) -> None:
    await shop.save(display_name="Win cash at https://evil.example/now " + "x" * 100)
    email = new_email()
    await invite(shop, email)
    message = (await auth.emails(email))[-1]
    assert "evil.example" not in message["text"] + message["subject"]
    assert message["text"].count("http") == 2  # the word is left, without a working address
    assert len(message["subject"]) < 120
    raw = await owner.scalar(
        text("SELECT count(*) FROM outbox_events WHERE kind = 'invitation' AND payload <> '{}'")
    )
    assert raw == 0


async def test_invitations_are_limited(auth: Auth, shop: Shop) -> None:
    email = new_email()
    for _ in range(20):
        await invite(shop, email)
    body = {"email": email, "role": "member"}
    refused(await shop.http.post("team/invitations", json=body), 429, "too_many_attempts")


async def test_changes_are_in_the_businesss_log(
    auth: Auth, shop: Shop, owner: AsyncConnection
) -> None:
    _, user_id, email = await join(auth, shop, "member")
    await shop.http.patch(f"team/{user_id}", json={"role": "admin"})
    await shop.http.delete(f"team/{user_id}")
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        rows = (
            await session.execute(
                text(
                    "SELECT action, changes::text FROM audit_log WHERE target_type IN "
                    "('invitation', 'membership') ORDER BY created_at, id"
                )
            )
        ).all()
    assert [r[0] for r in rows] == [
        "invitation.send",
        "invitation.accept",
        "membership.change_role",
        "membership.remove",
    ]
    assert email not in str(rows)


# Plans


@pytest.fixture
async def sold(auth: Auth, shop: Shop) -> Shop:
    """The same business, once the site sells plans."""
    auth.app.state.resources.billing = MockBilling()
    return shop


async def on(auth: Auth, shop: Shop, plan: str | None) -> None:
    await plans.set_plan(
        auth.app.state.resources.database,
        tenant_id=UUID(shop.id),
        plan_key=plan,
        reason="For this test",
    )


async def test_colleagues_come_with_professional_and_up(auth: Auth, sold: Shop) -> None:
    body = {"email": new_email(), "role": "member"}
    for plan in (None, "essential"):
        await on(auth, sold, plan)
        response = await sold.http.post("team/invitations", json=body)
        refused(response, 402, "plan_no_colleagues")
        assert "Professional, Executive and Premier" in response.json()["detail"]
        assert (await team(sold))["can_invite"] is False
    for plan in ("professional", "executive", "premier"):
        await on(auth, sold, plan)
        await invite(sold, new_email())


async def test_on_essential_colleagues_wait_and_come_back(auth: Auth, sold: Shop) -> None:
    await on(auth, sold, "professional")
    http, user_id, _ = await join(auth, sold)
    late = new_email()
    await invite(sold, late)
    token = await link(auth, late)

    await on(auth, sold, "essential")
    refused(await http.get("customers"), 402, "plan_no_colleagues")
    assert (await sold.http.get("customers")).status_code == 200
    # Nor by making them an owner, nor with a link sent before.
    promoted = await sold.http.patch(f"team/{user_id}", json={"role": "owner"})
    refused(promoted, 402, "plan_no_colleagues")
    body = {
        "token": token,
        "full_name": "Late",
        "password": PASSWORD,
        "terms_version": TERMS_VERSION,
    }
    new = await auth.browser().post("http://localhost/api/v1/invitations/accept-as-new", json=body)
    refused(new, 402, "plan_no_colleagues")
    assert (await login(auth.browser(), late)).status_code == 401  # and no account was made

    await on(auth, sold, "professional")
    assert (await http.get("customers")).status_code == 200
    await on(auth, sold, "essential")
    assert (await http.post("team/leave")).status_code == 204


async def test_a_paused_role_is_still_checked_first(auth: Auth, sold: Shop) -> None:
    await on(auth, sold, "essential")
    await set_membership(auth.app.state.resources.database, sold, role="member")
    refused(await sold.http.get("customers"), 403, "not_allowed")


def test_what_each_role_is_called_covers_every_role_offered() -> None:
    assert set(people.WHAT) == {"admin", "member"}
