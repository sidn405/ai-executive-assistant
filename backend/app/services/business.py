"""Creating a business and keeping its profile, hours and closures."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, select

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.models import (
    Assistant,
    BusinessClosure,
    BusinessHours,
    BusinessProfile,
    Faq,
    IndustryTemplate,
    Membership,
    Service,
    Tenant,
)
from app.services import audit, automations
from app.services.assistant import DEFAULT_NAME

DAY = 24 * 60
WEEK = 7 * DAY


@dataclass(frozen=True)
class Profile:
    details: BusinessProfile
    hours: Sequence[BusinessHours]
    closures: Sequence[BusinessClosure]


def hours_overlap(periods: Sequence[tuple[int, time, time]]) -> bool:
    """Whether any (weekday, opens, closes) periods overlap, including overnight and Sunday
    into Monday."""
    spans = []
    for weekday, opens, closes in periods:
        start = weekday * DAY + opens.hour * 60 + opens.minute
        end = weekday * DAY + closes.hour * 60 + closes.minute
        spans.append((start, end if closes > opens else end + DAY))
    spans.sort()
    if not spans:
        return False
    following = [*spans[1:], (spans[0][0] + WEEK, 0)]
    return any(end > start for (_, end), (start, _) in zip(spans, following, strict=True))


async def list_templates(database: Database) -> list[IndustryTemplate]:
    async with database.system_session() as session:
        return list(await session.scalars(select(IndustryTemplate).order_by(IndustryTemplate.name)))


async def create(
    database: Database,
    *,
    user_id: UUID,
    name: str,
    template_key: str,
    timezone: str,
    request_id: str | None,
    is_demo: bool = False,
    plan_required: bool = False,
    then: Callable[[Access], Awaitable[None]] | None = None,
) -> UUID:
    """A new business owned by `user_id`, with the template's services and common
    questions switched off.

    `then` finishes setting it up in the same transaction, so it exists complete or not at all.
    """
    tenant_id = uuid4()
    async with database.tenant_session(tenant_id, user_id=user_id) as session:
        template = await session.scalar(
            select(IndustryTemplate).where(IndustryTemplate.key == template_key)
        )
        if template is None:
            raise unknown_industry()
        suggested = template.content
        session.add(Tenant(id=tenant_id, name=name, is_demo=is_demo, plan_required=plan_required))
        await session.flush()
        session.add_all(
            [
                Membership(tenant_id=tenant_id, user_id=user_id, role="owner"),
                BusinessProfile(
                    tenant_id=tenant_id,
                    display_name=name,
                    industry_key=template.key,
                    timezone=timezone,
                    emergency_procedure=suggested.get("emergency"),
                    buffer_minutes=suggested.get("buffer_minutes", 0),
                    booking_days_ahead=suggested.get("booking_days_ahead", 30),
                ),
                Assistant(
                    tenant_id=tenant_id,
                    name=DEFAULT_NAME,
                    greeting=suggested["greeting"],
                    intake_questions=suggested.get("intake", []),
                    communication_style=suggested.get("style"),
                ),
            ]
        )
        for service in suggested["services"]:
            session.add(
                Service(
                    tenant_id=tenant_id,
                    name=service["name"],
                    description=service["description"],
                    price_type="quote_only",
                    active=False,
                )
            )
            await session.flush()  # one at a time, so the list keeps the template's order
        for question in suggested["faqs"]:
            session.add(Faq(tenant_id=tenant_id, question=question, answer="", active=False))
            await session.flush()
        access = Access(session, tenant_id, user_id, request_id, "owner")
        audit.record(
            access,
            "business.create",
            target=tenant_id,
            changes={"template": template.key, "template_version": template.version},
        )
        if then:
            await then(access)
    return tenant_id


async def get_profile(access: Access) -> Profile:
    session = access.session
    details = (await session.scalars(select(BusinessProfile))).one()
    hours = await session.scalars(
        select(BusinessHours).order_by(BusinessHours.weekday, BusinessHours.opens_at)
    )
    closures = await session.scalars(
        select(BusinessClosure).order_by(BusinessClosure.starts_on, BusinessClosure.id)
    )
    return Profile(details, hours.all(), closures.all())


async def update_profile(
    access: Access,
    *,
    version: int,
    details: dict[str, Any],
    hours: Sequence[tuple[int, time, time]] | None,
    closures: Sequence[tuple[date, date, str | None]] | None,
) -> Profile:
    """Change the given details. `hours` and `closures` replace the whole list when given."""
    session, tenant_id = access.session, access.tenant_id
    profile = (await session.scalars(select(BusinessProfile).with_for_update())).one()
    if profile.version != version:
        raise AppError(
            409,
            "changed_elsewhere",
            "Someone else saved changes first. Reload the page to see them, then try again.",
        )
    if hours is not None and hours_overlap(hours):
        raise AppError(422, "hours_overlap", "Some opening hours overlap. Adjust them and save.")
    industry = details.get("industry_key")
    if industry is not None and not await session.scalar(
        select(IndustryTemplate.id).where(IndustryTemplate.key == industry)
    ):
        raise unknown_industry()

    moved = "timezone" in details and details["timezone"] != profile.timezone
    for field, value in details.items():
        setattr(profile, field, value)
    if moved:
        await automations.time_zone_changed(access)
    if "display_name" in details:
        (await session.scalars(select(Tenant))).one().name = details["display_name"]
    if hours is not None:
        await session.execute(delete(BusinessHours))
        session.add_all(
            BusinessHours(tenant_id=tenant_id, weekday=day, opens_at=opens, closes_at=closes)
            for day, opens, closes in hours
        )
    if closures is not None:
        await session.execute(delete(BusinessClosure))
        session.add_all(
            BusinessClosure(tenant_id=tenant_id, starts_on=starts, ends_on=ends, reason=reason)
            for starts, ends, reason in closures
        )
    profile.version = version + 1
    changed = [*details, *(["hours"] if hours is not None else [])]
    changed += ["closures"] if closures is not None else []
    audit.record(access, "business.update", target=tenant_id, changes={"fields": sorted(changed)})
    await session.flush()
    return await get_profile(access)


def unknown_industry() -> AppError:
    return AppError(422, "unknown_industry", "Choose an industry from the list.")
