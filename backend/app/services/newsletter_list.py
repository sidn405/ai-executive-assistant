"""Who agreed to newsletters, and who asked to stop.

Consent belongs to an email address. The business records that someone agreed, and how. Someone who
unsubscribes can't be put back by the business: only the person can, with the link in an email
they were sent. Rows are never deleted, so an address that asked to stop stays known.

People with a link open a business's data without a signed-in member: only the business that the
link belongs to, and only to change their own row.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from app.auth.tenancy import Access
from app.auth.tokens import new_token
from app.database import Database
from app.errors import AppError
from app.models import BusinessProfile, Customer, CustomerContact, NewsletterSubscription
from app.services import audit
from app.services.calls import CallerLine
from app.services.customers import ending

log = structlog.get_logger()

State = Literal["not_asked", "agreed", "removed", "unsubscribed", "undeliverable"]
SHOWN = 1000
BY_THEMSELVES = "Asked for them again on the unsubscribe page"


@dataclass(frozen=True)
class Person:
    customer_id: UUID
    name: str | None
    email: str
    state: State
    how: str | None
    agreed_at: datetime | None
    ended_at: datetime | None


def _state(status: str | None, ended_by: str | None) -> State:
    if status is None:
        return "not_asked"
    if status == "agreed":
        return "agreed"
    if ended_by == "bounce":
        return "undeliverable"
    # Who marked an email as spam isn't shown: to the business they simply want no more.
    return "removed" if ended_by == "business" else "unsubscribed"


async def people(
    access: Access, customer_id: UUID | None = None, q: str | None = None
) -> list[Person]:
    """Customers' email addresses, with what each agreed to. `q` is part of a name or address."""
    s = NewsletterSubscription
    query = (
        select(Customer, CustomerContact.value, s)
        .join(CustomerContact, CustomerContact.customer_id == Customer.id)
        .outerjoin(s, s.email == CustomerContact.value)
        .where(CustomerContact.kind == "email", Customer.merged_into_id.is_(None))
        .order_by(func.lower(Customer.display_name).nulls_last(), CustomerContact.value)
        .limit(SHOWN)
    )
    if customer_id is not None:
        query = query.where(Customer.id == customer_id)
    if q and q.strip():
        q = q.strip()
        query = query.where(
            or_(
                Customer.display_name.icontains(q, autoescape=True),
                CustomerContact.value.icontains(q, autoescape=True),
            )
        )
    return [
        Person(
            customer.id,
            customer.display_name,
            email,
            _state(found.status, found.ended_by) if found else "not_asked",
            found.how if found else None,
            found.agreed_at if found else None,
            found.ended_at if found else None,
        )
        for customer, email, found in (await access.session.execute(query)).all()
    ]


def audience() -> Any:
    """The subscriptions a newsletter goes to: agreed, and still a customer's address."""
    s = NewsletterSubscription
    return (
        select(s.id)
        .join(CustomerContact, (CustomerContact.value == s.email))
        .join(Customer, Customer.id == CustomerContact.customer_id)
        .where(
            s.status == "agreed",
            CustomerContact.kind == "email",
            Customer.merged_into_id.is_(None),
        )
    )


async def audience_size(access: Access) -> int:
    found = audience().subquery()
    return int(await access.session.scalar(select(func.count()).select_from(found)) or 0)


async def record_agreed(access: Access, emails: Sequence[str], how: str) -> None:
    """All of them or none. Refused for an address whose owner unsubscribed."""
    wanted = sorted(set(emails))
    known = set(
        await access.session.scalars(
            select(CustomerContact.value).where(
                CustomerContact.kind == "email", CustomerContact.value.in_(wanted)
            )
        )
    )
    if known != set(wanted):
        raise AppError(422, "not_a_customer", "Only a customer's email address can be added.")
    s = NewsletterSubscription
    fresh = await access.session.scalars(
        insert(s)
        .values(
            [
                {
                    "tenant_id": access.tenant_id,
                    "email": email,
                    "token": new_token(),
                    "how": how,
                    "agreed_at": func.now(),
                    "recorded_by": access.user_id,
                }
                for email in wanted
            ]
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "email"])
        .returning(s.id)
    )
    added = set(fresh.all())
    rows = (
        await access.session.scalars(
            select(s)
            .where(s.email.in_(wanted))
            .order_by(s.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    if any(row.ended_by in ("customer", "complaint") for row in rows):
        raise AppError(
            409,
            "unsubscribed",
            "Someone here unsubscribed, so you can't add them back. They can do it themselves, "
            "with the link in the last newsletter they got.",
        )
    if any(row.ended_by == "bounce" for row in rows):
        raise AppError(
            409,
            "undeliverable",
            "Emails to an address here came back, so it can't be added. Ask the customer for one "
            "that works.",
        )
    for row in rows:
        if row.status == "ended":
            row.status, row.ended_at, row.ended_by = "agreed", None, None
            row.how, row.agreed_at, row.recorded_by = how, func.now(), access.user_id
        elif row.id not in added:
            continue  # already on the list, and how they first agreed is kept
        audit.record(
            access,
            "newsletter.agreed",
            target=row.id,
            changes={"ending": ending("email", row.email)},
        )


async def remove(access: Access, email: str) -> None:
    """Taken off by the business. An unsubscribed address stays unsubscribed."""
    row = await access.session.scalar(
        select(NewsletterSubscription)
        .where(NewsletterSubscription.email == email)
        .with_for_update()
    )
    if row is None:
        raise AppError(404, "not_found", "That address isn't on the list.")
    if row.status == "agreed":
        row.status, row.ended_at, row.ended_by = "ended", func.now(), "business"
        audit.record(
            access,
            "newsletter.removed",
            target=row.id,
            changes={"ending": ending("email", email)},
        )


# What someone with an unsubscribe link does


@dataclass(frozen=True)
class Standing:
    business: str
    subscribed: bool


async def by_link(
    database: Database, token: str, *, subscribed: bool | None = None, clicked: bool = False
) -> Standing:
    """What the link's address gets, after changing it to `subscribed` if that is given. The
    same change twice does nothing more."""
    async with database.system_session() as session:
        found = (
            await session.execute(
                text(
                    "SELECT tenant_id, subscription_id FROM subscription_for_unsubscribe_link(:t)"
                ),
                {"t": token},
            )
        ).first()
    if found is None:
        raise AppError(404, "no_such_link", "This link isn't valid. Open it from the email again.")
    async with CallerLine(database, found.tenant_id).open("member") as access:
        row = (
            await access.session.scalars(
                select(NewsletterSubscription)
                .where(NewsletterSubscription.id == found.subscription_id)
                .with_for_update()
            )
        ).one()
        if subscribed is False and row.ended_by not in ("customer", "complaint"):
            row.status, row.ended_at, row.ended_by = "ended", func.now(), "customer"
            audit.record(
                access,
                "newsletter.unsubscribed",
                target=row.id,
                changes={"one_click": clicked},
                actor_type="system",
            )
            log.info("newsletter_unsubscribed")
        elif subscribed is True and row.status == "ended":
            row.status, row.ended_at, row.ended_by = "agreed", None, None
            row.how, row.agreed_at, row.recorded_by = BY_THEMSELVES, func.now(), None
            audit.record(access, "newsletter.returned", target=row.id, actor_type="system")
        name = await access.session.scalar(select(BusinessProfile.display_name))
        return Standing(name or "", row.status == "agreed")
