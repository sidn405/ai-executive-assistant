"""The terms, privacy and refund pages, who runs the site, and what people agreed to."""

import re
from typing import get_args

import pytest
from sqlalchemy import text

from app import legal
from app.config import TERMS_VERSION, Settings
from app.workers.outbox import SignedMailer
from tests.browser import PASSWORD, Auth, login, new_email, register
from tests.shop import Shop

SITE = "http://localhost/api/v1/site"
RUNS = {
    "operator_name": "Example Company",
    "operator_address": "1 Example Street, Springfield",
    "contact_email": "help@example.com",
}
PAGES = get_args(legal.Page)


def settings(**more: str) -> Settings:
    return Settings(_env_file=None, app_env="test", product_name="Product", **more)  # type: ignore[arg-type]


async def agreements(auth: Auth, email: str) -> list[str]:
    async with auth.app.state.resources.database.system_session() as session:
        found = await session.scalars(
            text(
                "SELECT a.version FROM terms_agreements a JOIN users u ON u.id = a.user_id "
                "WHERE u.email = :email"
            ),
            {"email": email},
        )
        return list(found)


def test_the_text_goes_with_its_version() -> None:
    """If this fails you changed the text. Set TERMS_VERSION in app/config.py to today, so that
    everybody is asked to agree again, and DIGEST in app/legal to the new value. For a change that
    alters nothing people agreed to, such as a spelling mistake, only DIGEST."""
    assert legal.digest() == legal.DIGEST


@pytest.mark.parametrize("page", PAGES)
def test_every_blank_is_filled_in(page: legal.Page) -> None:
    written = legal.read(page, settings(**RUNS))
    assert "{" not in written
    assert "[company name]" not in written
    assert RUNS["contact_email"] in written
    assert "Product" in written
    # Addresses inside the site only, and only pages that exist.
    links = re.findall(r"\]\(([^)]*)\)", written)
    assert set(links) <= {f"/{p}" for p in PAGES}


def test_numbers_are_the_apps_own() -> None:
    terms, privacy = (legal.read(p, settings(**RUNS)) for p in ("terms", "privacy"))
    assert "We keep 1% of each" in terms
    assert "working for 5 days" in terms
    assert "erased 30 days later" in terms
    assert "| 90 days, unless" in privacy
    assert "| 30 days, in which" in privacy


async def test_anyone_can_read_them_and_sees_a_draft(auth: Auth) -> None:
    visitor = auth.browser()
    for page in PAGES:
        found = (await visitor.get(f"{SITE}/pages/{page}")).json()
        assert (found["title"], found["version"], found["draft"]) == (
            legal.TITLES[page],
            TERMS_VERSION,
            True,
        )
        assert "[contact email]" in found["text"]  # not made up while it isn't set
    assert (await visitor.get(f"{SITE}/pages/other")).status_code == 422
    assert (await visitor.get(SITE)).json()["contact"] is None

    auth.app.state.settings = settings(**RUNS, terms_approved=TERMS_VERSION)
    assert (await visitor.get(f"{SITE}/pages/terms")).json()["draft"] is False
    assert (await visitor.get(SITE)).json()["contact"] == {
        "name": "Example Company",
        "address": "1 Example Street, Springfield",
        "email": "help@example.com",
    }


@pytest.mark.parametrize("missing", RUNS)
def test_half_filled_in_details_are_not_shown(missing: str) -> None:
    some = settings(**{k: v for k, v in RUNS.items() if k != missing})
    assert legal.operator(some) is None
    assert legal.signature(some) == ""


def test_an_approval_ends_with_a_new_version() -> None:
    assert settings(terms_approved=TERMS_VERSION).terms_are_draft is False
    assert settings(terms_approved="2026-01-01").terms_are_draft
    assert settings().terms_are_draft


async def test_signing_up_records_the_version(auth: Auth) -> None:
    email, browser = new_email(), auth.browser()
    body = {"email": email, "password": PASSWORD, "full_name": "Test Person"}
    assert (await browser.post("register", json=body)).status_code == 422
    old = await browser.post("register", json=body | {"terms_version": "2026-01-01"})
    assert (old.status_code, old.json()["code"]) == (409, "terms_changed")
    assert await agreements(auth, email) == []

    await auth.verified(browser, email)
    assert await agreements(auth, email) == [TERMS_VERSION]
    assert (await browser.get("me")).json()["terms_due"] is False
    # Registering again changes nothing.
    assert (await register(auth.browser(), email)).status_code == 204
    assert await agreements(auth, email) == [TERMS_VERSION]


async def test_someone_who_agreed_to_another_version_is_asked_again(auth: Auth) -> None:
    email, browser = new_email(), auth.browser()
    await auth.verified(browser, email)
    async with auth.app.state.resources.database.system_session() as session:
        await session.execute(
            text(
                "UPDATE terms_agreements SET version = 'older' "
                "WHERE user_id = (SELECT id FROM users WHERE email = :email)"
            ),
            {"email": email},
        )
    assert (await browser.get("me")).json()["terms_due"] is True
    refused = await browser.post("agree-to-terms", json={"version": "older"})
    assert (refused.status_code, refused.json()["code"]) == (409, "terms_changed")
    assert (await browser.get("me")).json()["terms_due"] is True
    for _ in range(2):
        agreed = await browser.post("agree-to-terms", json={"version": TERMS_VERSION})
        assert agreed.status_code == 204
    assert (await browser.get("me")).json()["terms_due"] is False
    assert sorted(await agreements(auth, email)) == [TERMS_VERSION, "older"]  # both stay on record
    stranger = await auth.browser().post("agree-to-terms", json={"version": TERMS_VERSION})
    assert stranger.status_code == 401


async def test_a_colleague_agrees_too(auth: Auth, shop: Shop) -> None:
    email = new_email()
    assert (
        await shop.http.post("team/invitations", json={"email": email, "role": "member"})
    ).status_code == 204
    match = re.search(r"/invitation#(\S+)", (await auth.emails(email))[-1]["text"])
    assert match
    body = {"token": match[1], "full_name": "Sam Field", "password": PASSWORD}
    browser = auth.browser()
    address = "http://localhost/api/v1/invitations/accept-as-new"
    old = await browser.post(address, json=body | {"terms_version": "older"})
    assert (old.status_code, old.json()["code"]) == (409, "terms_changed")
    assert await agreements(auth, email) == []
    joined = await browser.post(address, json=body | {"terms_version": TERMS_VERSION})
    assert joined.status_code == 200
    assert await agreements(auth, email) == [TERMS_VERSION]


async def test_the_sites_own_emails_say_who_runs_it(auth: Auth, shop: Shop) -> None:
    signature = legal.signature(settings(**RUNS))
    assert signature.startswith("\n\n--\nProduct, from Example Company\n1 Example Street")
    assert legal.signature(settings()) == ""
    auth.worker._own_mailer = SignedMailer(auth.worker._mailer, signature)
    email = new_email()
    await register(auth.browser(), email)
    assert (await auth.emails(email))[-1]["text"].endswith("Questions? Write to help@example.com")
    # A business's own email to its customer says nothing about us.
    customer = new_email()
    made = await shop.http.post("customers", json={"display_name": "Dana Lee", "email": customer})
    assert made.status_code == 201, made.text
    sent = await shop.http.post(
        "emails",
        json={
            "customer_id": made.json()["id"],
            "subject": "Hello",
            "body": "See you soon.",
            "send": True,
        },
    )
    assert sent.status_code < 300, sent.text
    assert (await login(auth.browser(), email)).status_code == 403
    [letter] = await auth.emails(customer)
    assert "See you soon." in letter["text"]
    assert "help@example.com" not in str(letter)


async def test_the_record_ends_with_the_account(auth: Auth) -> None:
    email, browser = new_email(), auth.browser()
    await auth.verified(browser, email)
    assert (await browser.post("delete-account", json={"password": PASSWORD})).status_code == 204
    async with auth.app.state.resources.database.system_session() as session:
        left = await session.scalar(
            text(
                "SELECT count(*) FROM terms_agreements a JOIN users u ON u.id = a.user_id "
                "WHERE u.status = 'deleted'"
            )
        )
    assert left == 0
