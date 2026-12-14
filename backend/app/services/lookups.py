"""What the assistant can look up. Every answer comes from the owner's saved records."""

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import TEXT, cast, func, select
from sqlalchemy.dialects.postgresql import TSQUERY

from app.auth.tenancy import Access
from app.models import BusinessClosure, BusinessHours, BusinessProfile, Faq, Service

Facts = dict[str, Any]

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
PRICE_MEANING = {"fixed": "fixed price", "starting_at": "starting price", "hourly": "per hour"}
CHECK = "Not on record. Say you need to check with the owner."


async def business_info(access: Access) -> Facts:
    profile = await _profile(access)
    address = ", ".join(str(part) for part in (profile.address or {}).values() if part)
    policies = profile.policies or {}
    facts = {
        "name": profile.display_name,
        "description": profile.description,
        "phone": profile.phone,
        "email": profile.email,
        "website": profile.website,
        "address": address,
        "areas_served": profile.service_areas,
        "appointment_policy": policies.get("appointments"),
        "cancellation_policy": policies.get("cancellation"),
        "refund_policy": policies.get("refund"),
        "payment_policy": policies.get("payment"),
    }
    missing = [name for name, value in facts.items() if not value]
    known = {name: value for name, value in facts.items() if value}
    return known | ({"not_on_record_so_check_with_owner": missing} if missing else {})


async def business_hours(access: Access, *, now: datetime | None = None) -> Facts:
    profile = await _profile(access)
    local = (now or datetime.now().astimezone()).astimezone(ZoneInfo(profile.timezone))
    hours = (
        await access.session.scalars(
            select(BusinessHours).order_by(BusinessHours.weekday, BusinessHours.opens_at)
        )
    ).all()
    closures = (
        await access.session.scalars(
            select(BusinessClosure)
            # Yesterday's matter too: last night's opening may run past midnight.
            .where(BusinessClosure.ends_on >= local.date() - timedelta(days=1))
            .order_by(BusinessClosure.starts_on)
            .limit(20)
        )
    ).all()
    facts: Facts = {
        "local_time_now": f"{WEEKDAYS[local.weekday()]} {local:%Y-%m-%d %H:%M}",
        "time_zone": profile.timezone,
        "upcoming_closures": [
            {"from": str(c.starts_on), "to": str(c.ends_on)}
            for c in closures
            if c.ends_on >= local.date()
        ],
    }
    if not hours:
        return facts | {"opening_hours": CHECK}
    week: dict[str, list[str]] = {day: [] for day in WEEKDAYS}
    for period in hours:
        week[WEEKDAYS[period.weekday]].append(
            f"{period.opens_at:%H:%M} to {period.closes_at:%H:%M}"
        )
    return facts | {
        "open_now": is_open(local, hours, closures),
        "opening_hours": {day: periods or "closed" for day, periods in week.items()},
    }


def is_open(
    local: datetime, hours: Sequence[BusinessHours], closures: Sequence[BusinessClosure]
) -> bool:
    def closed(day: date) -> bool:
        return any(c.starts_on <= day <= c.ends_on for c in closures)

    clock = local.replace(tzinfo=None)
    for day in (clock.date(), clock.date() - timedelta(days=1)):
        for period in hours:
            if period.weekday != day.weekday() or closed(day):
                continue
            opens = datetime.combine(day, period.opens_at)
            closes = datetime.combine(day, period.closes_at)
            if period.closes_at <= period.opens_at:  # closes on the next day
                closes += timedelta(days=1)
            if opens <= clock < closes:
                return True
    return False


async def services(access: Access) -> Facts:
    """Without prices: those have their own tool, which the owner can switch off."""
    found = await _active_services(access)
    if not found:
        return {"services": [], "note": CHECK}
    details = [
        {"name": s.name, "description": s.description, "usual_minutes": s.duration_minutes}
        for s in found
    ]
    return {"services": [{k: v for k, v in item.items() if v} for item in details]}


async def service_price(access: Access, name: str) -> Facts:
    found = await _active_services(access)
    service = next((s for s in found if s.name.casefold() == name.strip().casefold()), None)
    if service is None:
        return {"price": None, "note": CHECK, "services_offered": [s.name for s in found]}
    if service.price_minor is None or not service.is_quotable:
        # A price kept private looks the same as no price, so it cannot be hinted at.
        return {
            "service": service.name,
            "price": None,
            "note": "The owner quotes this personally. Say you need to check with the owner.",
        }
    return {
        "service": service.name,
        "price": f"{service.price_minor / 100:,.2f} {service.currency}",
        "meaning": PRICE_MEANING[service.price_type],
    }


async def faqs(access: Access, query: str) -> Facts:
    active = select(Faq.question, Faq.answer).where(Faq.active)
    # Any shared word counts: people rarely phrase a question the way the owner did.
    every_word = cast(func.plainto_tsquery("english", query), TEXT)
    any_word = cast(func.replace(every_word, "&", "|"), TSQUERY)
    matches = await access.session.execute(
        active.where(Faq.search.op("@@")(any_word))
        .order_by(func.ts_rank(Faq.search, any_word).desc(), Faq.id)
        .limit(5)
    )
    answers = [{"question": question, "answer": answer} for question, answer in matches]
    if answers:
        return {"answers": answers}
    others = await access.session.scalars(
        select(Faq.question).where(Faq.active).order_by(Faq.id).limit(30)
    )
    return {"answers": [], "note": CHECK, "questions_with_answers": list(others)}


async def _profile(access: Access) -> BusinessProfile:
    return (await access.session.scalars(select(BusinessProfile))).one()


async def _active_services(access: Access) -> Sequence[Service]:
    return (
        await access.session.scalars(select(Service).where(Service.active).order_by(Service.id))
    ).all()
