"""Newsletters and flyers: drafts, the monthly limit, and sending to those who agreed.

An owner approves each one, and says how many people it goes to: if that is no longer the number,
it isn't sent. Everyone it goes to gets a row first, in the same transaction, so the plan's limit
holds however many are approved at once. Then emails leave in batches, one job each, spaced out so
that other work isn't kept waiting. Just before a batch leaves, whoever has unsubscribed since is
left out. The mail provider's key names the batch's exact contents, so repeating a job sends
nothing twice. A large one waits after its first batch, so that a list of dead addresses is noticed
(`newsletter_delivery`) before the rest leaves.

Bodies and addresses are never logged or audited.
"""

import asyncio
import hashlib
from base64 import b64encode
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import func, select, text, update

from app.auth.tenancy import Access
from app.auth.tokens import new_token
from app.database import Database
from app.errors import AppError
from app.integrations.ports import MOST_AT_ONCE, BulkEmail, Mailer
from app.integrations.weasyprint import render_one_page
from app.models import (
    BusinessProfile,
    DocumentSettings,
    Membership,
    Newsletter,
    NewsletterSend,
    NewsletterSubscription,
    User,
)
from app.services import (
    audit,
    billing,
    newsletter_delivery,
    newsletter_layout,
    newsletter_list,
    outbox,
    plans,
)
from app.services.calls import CallerLine
from app.services.document_pdf import phone
from app.services.newsletter_layout import Sender
from app.utils.alerts import where

log = structlog.get_logger()

Kind = Literal["newsletter", "flyer"]
MOST_DRAFTS = 50
SHOWN = 100
BATCH_EVERY = timedelta(seconds=5)
FIRST_WAIT = timedelta(minutes=3)  # most bounces are reported within seconds
COUNTS = ("people", "sent", "skipped", "failed", "stopped", "undelivered", "complained")
SEND_SECONDS = 30  # under the worker's own limit, so a slow provider is seen here


@dataclass(frozen=True)
class Allowance:
    included: bool
    plans: list[str]  # names of the plans that include newsletters
    monthly: int | None  # None: no limit, while nobody can buy a plan
    used: int
    renews_at: datetime | None

    @property
    def left(self) -> int | None:
        return None if self.monthly is None else max(self.monthly - self.used, 0)


@dataclass(frozen=True)
class Row:
    newsletter: Newsletter
    has_picture: bool
    people: int
    sent: int
    skipped: int
    failed: int
    stopped: int
    undelivered: int
    complained: int


async def allowance(access: Access, *, plans_on: bool) -> Allowance:
    session = access.session
    if not plans_on:
        return Allowance(True, [], None, 0, None)
    names = [p.name for p in await plans.every_plan(session) if p.newsletter_emails]
    found = await plans.current(session)
    if (
        found is None
        or not found[0].newsletter_emails
        or await plans.standing_of(session, found[1]) not in plans.WORKING
    ):
        return Allowance(False, names, 0, 0, None)
    plan, subscription = found
    starts_at, ends_at = plans.period(subscription.started_at, datetime.now(UTC))
    used = await session.scalar(
        select(func.count()).where(
            NewsletterSend.status.in_(("queued", "sent")), NewsletterSend.created_at >= starts_at
        )
    )
    return Allowance(True, names, plan.newsletter_emails, used or 0, ends_at)


async def check_plan(access: Access, *, plans_on: bool) -> Allowance:
    has = await allowance(access, plans_on=plans_on)
    if not has.included:
        raise AppError(
            402,
            "plan_no_newsletters",
            f"Newsletters and flyers come with {plans.named(has.plans)}.",
        )
    return has


# Drafts


def _query() -> Any:
    counts = (
        select(
            NewsletterSend.newsletter_id,
            func.count().label("people"),
            *(
                func.count().filter(NewsletterSend.status == s).label(s)
                for s in ("sent", "skipped", "failed", "stopped")
            ),
            func.count()
            .filter(NewsletterSend.outcome.in_(("bounced", "blocked")))
            .label("undelivered"),
            func.count().filter(NewsletterSend.outcome == "complained").label("complained"),
        )
        .group_by(NewsletterSend.newsletter_id)
        .subquery()
    )
    return select(
        Newsletter,
        Newsletter.picture_text.is_not(None),
        *(func.coalesce(counts.c[c], 0) for c in COUNTS),
    ).outerjoin(counts, counts.c.newsletter_id == Newsletter.id)


async def list_newsletters(access: Access) -> list[Row]:
    """Drafts first, then the latest sent."""
    rows = await access.session.execute(
        _query()
        .order_by(
            (Newsletter.status == "draft").desc(), Newsletter.created_at.desc(), Newsletter.id
        )
        .limit(SHOWN)
    )
    return [Row(*row) for row in rows.all()]


async def get_newsletter(access: Access, newsletter_id: UUID) -> Row:
    row = (await access.session.execute(_query().where(Newsletter.id == newsletter_id))).first()
    if row is None:
        raise _missing()
    return Row(*row)


def _missing() -> AppError:
    return AppError(404, "not_found", "There is no such newsletter.")


async def create(access: Access, wanted: dict[str, Any], *, plans_on: bool) -> UUID:
    await check_plan(access, plans_on=plans_on)
    drafts = await access.session.scalar(select(func.count()).where(Newsletter.status == "draft"))
    if (drafts or 0) >= MOST_DRAFTS:
        raise AppError(409, "too_many", f"You have {MOST_DRAFTS} drafts. Send or delete one first.")
    made = Newsletter(
        tenant_id=access.tenant_id, files_token=new_token(), created_by=access.user_id, **wanted
    )
    access.session.add(made)
    await access.session.flush()
    audit.record(access, "newsletter.create", target=made.id, changes={"kind": made.kind})
    return made.id


async def _draft(access: Access, newsletter_id: UUID) -> Newsletter:
    found = await access.session.scalar(
        select(Newsletter).where(Newsletter.id == newsletter_id).with_for_update()
    )
    if found is None:
        raise _missing()
    if found.status != "draft":
        raise AppError(409, "not_a_draft", "This was already sent, so it can't be changed.")
    return found


async def save(access: Access, newsletter_id: UUID, wanted: dict[str, Any]) -> None:
    found = await _draft(access, newsletter_id)
    changed = sorted(k for k, v in wanted.items() if getattr(found, k) != v)
    for name in changed:
        setattr(found, name, wanted[name])
    if changed:
        audit.record(access, "newsletter.edit", target=newsletter_id, changes={"fields": changed})


async def set_picture(
    access: Access, newsletter_id: UUID, picture: bytes | None, shows: str | None
) -> None:
    found = await _draft(access, newsletter_id)
    found.picture, found.picture_text = picture, shows
    audit.record(
        access,
        "newsletter.picture",
        target=newsletter_id,
        changes={"picture": "set" if picture else "removed"},
    )


async def delete(access: Access, newsletter_id: UUID) -> None:
    await access.session.delete(await _draft(access, newsletter_id))
    audit.record(access, "newsletter.delete", target=newsletter_id)


# How it looks


def _address(profile: BusinessProfile) -> str:
    stored = profile.address or {}
    names = ("street", "unit", "city", "region", "postal_code", "country")
    return ", ".join(str(stored[n]) for n in names if stored.get(n))


def has_address(profile: BusinessProfile) -> bool:
    """Enough for a letter to arrive, which each email must show by law."""
    stored = profile.address or {}
    return all(stored.get(n) for n in ("street", "city", "region", "postal_code"))


async def _profile(access: Access) -> BusinessProfile:
    return (await access.session.scalars(select(BusinessProfile))).one()


async def address_known(access: Access) -> bool:
    return has_address(await _profile(access))


async def _sender(access: Access, logo_url: str | None) -> Sender:
    profile, settings = await _profile(access), await billing.settings(access)
    return Sender(
        name=" ".join(profile.display_name.split()),
        address=_address(profile),
        phone=phone(profile.phone),
        website=profile.website,
        accent=settings.accent_color,
        logo_url=logo_url if settings.logo_type else None,
    )


def _embedded(content: bytes | None, kind: str) -> str | None:
    return f"data:image/{kind};base64,{b64encode(content).decode()}" if content else None


async def _picture(access: Access, newsletter_id: UUID) -> bytes | None:
    return await access.session.scalar(
        select(Newsletter.picture).where(Newsletter.id == newsletter_id)
    )


async def preview(access: Access, newsletter_id: UUID) -> str:
    """The email, with its pictures inside, so that looking at it fetches nothing."""
    row = await get_newsletter(access, newsletter_id)
    logo = _embedded(await billing.logo(access), "png")
    return newsletter_layout.email_html(
        row.newsletter,
        await _sender(access, logo),
        picture_url=_embedded(await _picture(access, newsletter_id), "jpeg"),
        unsubscribe_url="#",
    )


async def flyer_pdf(access: Access, newsletter_id: UUID) -> bytes:
    row = await get_newsletter(access, newsletter_id)
    if row.newsletter.kind != "flyer":
        raise AppError(404, "not_a_flyer", "Only a flyer can be printed.")
    logo = _embedded(await billing.logo(access), "png")
    business = await _sender(access, logo)
    picture = _embedded(await _picture(access, newsletter_id), "jpeg")
    pages = [
        newsletter_layout.flyer_page(
            row.newsletter, business, picture_url=picture, size=size, picture_height=height
        )
        for size, height in newsletter_layout.FLYER_SIZES
    ]
    return await asyncio.to_thread(render_one_page, pages)


async def file_for_link(
    database: Database, token: str, which: Literal["picture", "logo"]
) -> bytes | None:
    """For a mail program showing an email. The long token names one newsletter."""
    async with database.system_session() as session:
        found = (
            await session.execute(
                text("SELECT tenant_id, newsletter_id FROM newsletter_for_files(:t)"),
                {"t": token},
            )
        ).first()
    if found is None:
        return None
    async with CallerLine(database, found.tenant_id).open("member") as access:
        if which == "logo":
            return await access.session.scalar(select(DocumentSettings.logo))
        return await _picture(access, found.newsletter_id)


# Sending


async def approve(
    access: Access, newsletter_id: UUID, expected_people: int, *, plans_on: bool
) -> None:
    """An owner's approval of this newsletter, to this many people."""
    # One approval at a time for a business, so two can't both use the last of the month's emails.
    await newsletter_delivery.one_at_a_time(access.session, access.tenant_id)
    found = await _draft(access, newsletter_id)
    has = await check_plan(access, plans_on=plans_on)
    if await newsletter_delivery.paused(access.session):
        raise AppError(
            409, "newsletters_paused", "Your newsletters are paused. The Newsletters page says why."
        )
    if not has_address(await _profile(access)):
        raise AppError(
            409,
            "address_needed",
            "Add your business's full postal address in Settings first. The law asks for it in "
            "every newsletter.",
        )
    # The newest first: they are the likeliest to be wrong, and the first batch is the trial.
    people: Sequence[UUID] = (
        await access.session.scalars(
            newsletter_list.audience().order_by(NewsletterSubscription.id.desc())
        )
    ).all()
    if not people:
        raise AppError(409, "nobody", "Nobody on your list has agreed to newsletters yet.")
    if len(people) != expected_people:
        raise AppError(
            409,
            "list_changed",
            f"Your list has changed: it would now go to {len(people):,}. Check and send again.",
        )
    if has.left is not None and len(people) > has.left:
        assert has.renews_at and has.monthly is not None  # noqa: S101 - a limit has both
        raise AppError(
            409,
            "newsletter_limit",
            f"This would go to {len(people):,} people, and {has.left:,} of your plan's "
            f"{has.monthly:,} emails are left this period. More become available on "
            f"{has.renews_at:%B} {has.renews_at.day} (UTC).",
        )
    found.status, found.approved_by, found.approved_at = "sending", access.user_id, func.now()
    await access.session.flush()
    access.session.add_all(
        NewsletterSend(
            tenant_id=access.tenant_id,
            newsletter_id=newsletter_id,
            subscription_id=person,
            batch=i // MOST_AT_ONCE,
        )
        for i, person in enumerate(people)
    )
    for batch in range((len(people) - 1) // MOST_AT_ONCE + 1):
        wait = FIRST_WAIT + batch * BATCH_EVERY if batch else timedelta(0)
        await outbox.enqueue_newsletter_batch(
            access.session, access.tenant_id, newsletter_id, batch, wait
        )
    audit.record(
        access, "newsletter.approve", target=newsletter_id, changes={"people": len(people)}
    )


async def ask_for_test(access: Access, newsletter_id: UUID) -> None:
    await get_newsletter(access, newsletter_id)
    assert access.user_id  # noqa: S101 - `open` checked the membership
    await outbox.enqueue_newsletter_test(
        access.session, access.tenant_id, newsletter_id, access.user_id
    )


def _files(origin: str, newsletter: Newsletter) -> str:
    return f"{origin}/api/v1/newsletter-files/{newsletter.files_token}"


def _email(
    newsletter: Newsletter,
    business: Sender,
    origin: str,
    to: str,
    token: str | None,
    labels: dict[str, str],
) -> BulkEmail:
    page = f"{origin}/unsubscribe"
    if token:  # after "#", so that browsers never send it to a server or in a Referer header
        page += f"#{token}"
    picture = f"{_files(origin, newsletter)}/picture" if newsletter.picture_text else None
    return BulkEmail(
        to=to,
        subject=newsletter.subject if token else f"[Test] {newsletter.subject}",
        text=newsletter_layout.email_text(newsletter, business, unsubscribe_url=page),
        html=newsletter_layout.email_html(
            newsletter, business, picture_url=picture, unsubscribe_url=page
        ),
        unsubscribe_url=f"{origin}/api/v1/unsubscribe/one-click?t={token}" if token else None,
        labels=labels,
    )


async def send_test(
    database: Database,
    mailer: Mailer,
    origin: str,
    tenant_id: UUID,
    newsletter_id: UUID,
    user_id: UUID,
    job_id: UUID,
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        newsletter = await access.session.get(Newsletter, newsletter_id)
        to = await access.session.scalar(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(User.id == user_id, Membership.status == "active")
        )
        if newsletter is None or to is None:
            return
        business = await _sender(access, f"{_files(origin, newsletter)}/logo")
        reply_to = (await _profile(access)).email
        await mailer.send_many(
            [_email(newsletter, business, origin, to, None, {})],
            idempotency_key=f"newsletter-test-{job_id}",
            sender_name=business.name,
            reply_to=reply_to,
        )
    log.info("newsletter_test_sent")


async def send_batch(
    database: Database,
    mailer: Mailer,
    origin: str,
    tenant_id: UUID,
    newsletter_id: UUID,
    batch: int,
    *,
    last_try: bool,
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        session = access.session
        # Locked while sending, so two workers can't both send it.
        newsletter = await session.scalar(
            select(Newsletter).where(Newsletter.id == newsletter_id).with_for_update()
        )
        if newsletter is None or newsletter.status != "sending":
            return
        rows = (
            await session.execute(
                select(NewsletterSend, NewsletterSubscription)
                .join(
                    NewsletterSubscription,
                    NewsletterSubscription.id == NewsletterSend.subscription_id,
                )
                .where(
                    NewsletterSend.newsletter_id == newsletter_id,
                    NewsletterSend.batch == batch,
                    NewsletterSend.status == "queued",
                )
                .order_by(NewsletterSend.id)
            )
        ).all()
        # Asked again now: someone may have stopped, or left, since it was approved.
        still = set(
            await session.scalars(
                newsletter_list.audience().where(
                    NewsletterSubscription.id.in_([s.id for _, s in rows])
                )
            )
        )
        stopped = await newsletter_delivery.paused(session) is not None
        going = [(send, person) for send, person in rows if person.id in still and not stopped]
        for send, person in rows:
            if person.id not in still:
                send.status = "skipped"
            elif stopped:
                send.status = "stopped"
        if going:
            business = await _sender(access, f"{_files(origin, newsletter)}/logo")
            emails = [
                _email(
                    newsletter,
                    business,
                    origin,
                    person.email,
                    person.token,
                    {"tenant_id": str(tenant_id), "newsletter_send": str(send.id)},
                )
                for send, person in going
            ]
            refused = await _send_many(
                mailer,
                emails,
                f"newsletter-{newsletter_id}-{batch}",
                business.name,
                (await _profile(access)).email,
                last_try=last_try,
            )
            for i, (send, _) in enumerate(going):
                send.status = "failed" if i in refused else "sent"
                send.sent_at = None if i in refused else func.now()
            log.info("newsletter_batch_sent", emails=len(going), refused=len(refused))
        await session.flush()
        left = await session.scalar(
            select(func.count()).where(
                NewsletterSend.newsletter_id == newsletter_id, NewsletterSend.status == "queued"
            )
        )
        if not left:
            await session.execute(
                update(Newsletter)
                .where(Newsletter.id == newsletter_id)
                .values(status="sent", finished_at=func.now())
            )


async def _send_many(
    mailer: Mailer,
    emails: Sequence[BulkEmail],
    name: str,
    sender_name: str,
    reply_to: str | None,
    *,
    last_try: bool,
) -> set[int]:
    contents = repr(([asdict(e) for e in emails], sender_name, reply_to))
    key = f"{name}-{hashlib.sha256(contents.encode()).hexdigest()[:24]}"
    try:
        async with asyncio.timeout(SEND_SECONDS):
            return await mailer.send_many(
                emails, idempotency_key=key, sender_name=sender_name, reply_to=reply_to
            )
    except Exception as error:
        if not last_try:
            raise
        log.error("newsletter_batch_failed", error_type=type(error).__name__, at=where(error))
        return set(range(len(emails)))
