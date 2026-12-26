"""What became of newsletters after they were sent, and pausing a business whose list does harm.

Every business sends from the site's one domain, so one bad list could stop everybody's email. An
address that doesn't exist, or whose reader marked an email as spam, comes off the list and the
business can't put it back. Too many of either, and the business's newsletters pause until the
site's operator lifts it.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import MailNotice
from app.models import (
    AuditEntry,
    Newsletter,
    NewsletterPause,
    NewsletterSend,
    NewsletterSubscription,
    PlatformAccess,
    Tenant,
)
from app.services import audit, plans
from app.services.calls import CallerLine

log = structlog.get_logger()

WINDOW = timedelta(days=30)


@dataclass(frozen=True)
class Limit:
    """Reached at this many, if they are also more than this share of the emails."""

    count: int
    share: float


# The provider asks for under 4% and 0.08% over the whole site. A count as well, so that one
# complaint in a list of fifty isn't enough.
BOUNCES = Limit(5, 0.04)
COMPLAINTS = Limit(2, 0.001)


async def one_at_a_time(session: AsyncSession, tenant_id: UUID) -> None:
    """Until the transaction ends, for whatever depends on a business's newsletters so far."""
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"newsletters:{tenant_id}", 0)))
    )


async def paused(session: AsyncSession) -> NewsletterPause | None:
    return (
        await session.scalars(select(NewsletterPause).where(NewsletterPause.lifted_at.is_(None)))
    ).one_or_none()


async def receive(database: Database, notice: MailNotice) -> None:
    """Notes a signed notice. A repeat changes nothing."""
    async with CallerLine(database, notice.tenant_id).open("member") as access:
        session = access.session
        # A notice can come while its batch is still being saved: this waits for the batch, so that
        # the share is of all the emails that went.
        newsletter_id = await session.scalar(
            select(NewsletterSend.newsletter_id).where(NewsletterSend.id == notice.send_id)
        )
        if newsletter_id is None:
            log.warning("mail_notice_unknown_email")
            return
        await session.execute(
            select(Newsletter.id).where(Newsletter.id == newsletter_id).with_for_update()
        )
        await one_at_a_time(session, access.tenant_id)
        send = (
            await session.scalars(
                select(NewsletterSend).where(NewsletterSend.id == notice.send_id).with_for_update()
            )
        ).one()
        # A complaint says more than whatever came before it.
        if send.outcome is not None and (send.outcome, notice.outcome) not in (
            ("bounced", "complained"),
            ("blocked", "complained"),
        ):
            return
        send.outcome = notice.outcome
        await _take_off(access, send.subscription_id, notice)
        await session.flush()
        log.info("newsletter_outcome", outcome=notice.outcome)
        await _check(access)


async def _take_off(access: Access, subscription_id: UUID, notice: MailNotice) -> None:
    row = (
        await access.session.scalars(
            select(NewsletterSubscription)
            .where(NewsletterSubscription.id == subscription_id)
            .with_for_update()
        )
    ).one()
    complained = notice.outcome == "complained"
    if row.ended_by in ("customer", "complaint") or (row.ended_by == "bounce" and not complained):
        return
    row.status, row.ended_at = "ended", func.now()
    row.ended_by = "complaint" if complained else "bounce"
    audit.record(
        access,
        "newsletter.complained" if complained else "newsletter.undeliverable",
        target=row.id,
        actor_type="system",
    )


async def _check(access: Access) -> None:
    session = access.session
    if await paused(session):
        return
    since = datetime.now(UTC) - WINDOW
    lifted = await session.scalar(select(func.max(NewsletterPause.lifted_at)))
    if lifted and lifted > since:  # what the operator already looked at isn't held against them
        since = lifted
    s = NewsletterSend
    emails, bounced, complained = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(s.outcome == "bounced"),
                func.count().filter(s.outcome == "complained"),
            ).where(or_(s.status == "sent", s.outcome.is_not(None)), s.created_at >= since)
        )
    ).one()
    reason: Literal["bounces", "complaints"]
    if _over(complained, emails, COMPLAINTS):
        reason, harmed = "complaints", complained
    elif _over(bounced, emails, BOUNCES):
        reason, harmed = "bounces", bounced
    else:
        return
    session.add(
        NewsletterPause(tenant_id=access.tenant_id, reason=reason, emails=emails, harmed=harmed)
    )
    changes = {"reason": reason, "emails": emails, "harmed": harmed}
    audit.record(access, "newsletter.paused", changes=changes, actor_type="system")
    log.warning("newsletters_paused", tenant_id=str(access.tenant_id), **changes)


def _over(harmed: int, emails: int, limit: Limit) -> bool:
    return harmed >= limit.count and harmed > emails * limit.share


async def resume(
    database: Database, *, tenant_id: UUID, reason: str, operator_id: UUID, request_id: str | None
) -> None:
    """For the site's operator."""
    reason = plans.clean_reason(reason)
    async with database.tenant_session(tenant_id) as session:
        if await session.scalar(select(Tenant.id)) is None:
            raise AppError(404, "no_such_business", "There is no business with that id.")
        await one_at_a_time(session, tenant_id)
        pause = await paused(session)
        if pause is None:
            raise AppError(409, "not_paused", "This business's newsletters aren't paused.")
        pause.lifted_at = func.now()
        session.add(
            AuditEntry(
                tenant_id=tenant_id,
                actor_type="platform_admin",
                actor_id=operator_id,
                action="newsletter.resume",
                target_type="newsletter",
                target_id=None,
                changes={"reason": reason},
                request_id=request_id,
            )
        )
        session.add(
            PlatformAccess(
                user_id=operator_id,
                action="resume_newsletters",
                business_id=tenant_id,
                reason=reason,
            )
        )
