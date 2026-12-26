"""Suppliers, what a business buys from them, and the orders.

No order leaves without the owner's approval. An order is prepared by hand or, for a supply on a
schedule, on its day; either way it is a draft. Approving one that goes by email queues it, and the
outbox job sends exactly the text that was approved, at most once. The app can't phone a supplier or
buy from a shop's site, and holds no card for either: for those the owner gets the list, places the
order and says so.

What the owner approves is what they saw: the page sends back `seen`, a fingerprint of the
supplier's contact and the whole order, and a different one is refused. The assistant has no part
in any of it.

Names, notes and contact details are never logged or audited.
"""

import hashlib
import json
from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import func, select

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import TransactionalMailer
from app.models import BusinessProfile, Supplier, Supply, SupplyOrder, SupplyOrderLine
from app.services import audit, outbox, plans
from app.services.calls import CallerLine
from app.services.document_pdf import phone, quantity

log = structlog.get_logger()

Way = Literal["email", "phone", "online"]
Every = Literal["week", "month"]
OrderStatus = Literal["draft", "queued", "ordered", "failed", "discarded"]
MOST_SUPPLIERS = 50
MOST_SUPPLIES = 200  # and lines on one order
WAITING_MOST = 100
EMAILS_PER_DAY = 20  # orders by email; more is a mistake
SHOWN = 100  # orders no longer waiting


@dataclass(frozen=True)
class Included:
    allowed: bool
    plans: list[str]  # names of the plans that include supplies


@dataclass(frozen=True)
class Line:
    name: str
    quantity: Decimal
    unit: str | None = None
    link: str | None = None
    supply_id: UUID | None = None


@dataclass(frozen=True)
class Order:
    order: SupplyOrder
    supplier_name: str
    order_by: str | None
    contact: str | None
    account_number: str | None
    lines: Sequence[SupplyOrderLine]
    subject: str | None  # of the email, as it would go or went
    text: str | None
    seen: str | None  # for a draft: what approving it must send back


# Which plans


async def included(access: Access, *, plans_on: bool) -> Included:
    """Only while a plan that has them is in force. While nobody can buy a plan, none is asked
    for."""
    if not plans_on:
        return Included(True, [])
    session = access.session
    names = [p.name for p in await plans.every_plan(session) if p.supplies]
    found = await plans.current(session)
    allowed = bool(
        found and found[0].supplies and await plans.standing_of(session, found[1]) in plans.WORKING
    )
    return Included(allowed, names)


async def check_plan(access: Access, *, plans_on: bool) -> None:
    has = await included(access, plans_on=plans_on)
    if not has.allowed:
        raise AppError(
            402,
            "plan_no_supplies",
            f"Supplies and orders come with the {' and '.join(has.plans)} plans.",
        )


# When a supply comes round


def next_day(every: str, count: int, starts_on: date, after: date) -> date:
    """The first of its days later than `after`. A day a month doesn't have is its last day."""
    if starts_on > after:
        return starts_on
    if every == "week":
        step = timedelta(weeks=count)
        return starts_on + step * ((after - starts_on) // step + 1)
    months = 0
    while True:
        months += count
        year, month = divmod(starts_on.year * 12 + starts_on.month - 1 + months, 12)
        found = date(year, month + 1, min(starts_on.day, monthrange(year, month + 1)[1]))
        if found > after:
            return found


async def _today(access: Access) -> date:
    profile = await _profile(access)
    return datetime.now(UTC).astimezone(ZoneInfo(profile.timezone)).date()


async def _profile(access: Access) -> BusinessProfile:
    return (await access.session.scalars(select(BusinessProfile))).one()


async def can_email(access: Access) -> bool:
    """Suppliers answer to the business's own address, so it needs one."""
    return (await _profile(access)).email is not None


# Suppliers and supplies


async def suppliers(access: Access) -> Sequence[Supplier]:
    found = await access.session.scalars(
        select(Supplier).order_by(func.lower(Supplier.name), Supplier.id)
    )
    return found.all()


async def supplies(access: Access) -> Sequence[Supply]:
    found = await access.session.scalars(
        select(Supply).order_by(func.lower(Supply.name), Supply.id)
    )
    return found.all()


async def add_supplier(access: Access, values: dict[str, Any], *, plans_on: bool) -> Supplier:
    await check_plan(access, plans_on=plans_on)
    if (await access.session.scalar(select(func.count(Supplier.id))) or 0) >= MOST_SUPPLIERS:
        raise AppError(409, "too_many", f"You can have up to {MOST_SUPPLIERS} suppliers.")
    supplier = Supplier(tenant_id=access.tenant_id, created_by=access.user_id, **values)
    access.session.add(supplier)
    await access.session.flush()
    audit.record(
        access, "supplier.create", target=supplier.id, changes={"order_by": supplier.order_by}
    )
    return supplier


async def change_supplier(
    access: Access, supplier_id: UUID, values: dict[str, Any], *, plans_on: bool
) -> Supplier:
    await check_plan(access, plans_on=plans_on)
    supplier = await _supplier(access, supplier_id)
    changed = sorted(k for k, v in values.items() if getattr(supplier, k) != v)
    for name, value in values.items():
        setattr(supplier, name, value)
    await access.session.flush()
    audit.record(access, "supplier.update", target=supplier.id, changes={"fields": changed})
    return supplier


async def delete_supplier(access: Access, supplier_id: UUID) -> None:
    """What was bought from them goes too. Past orders stay, with the supplier's name."""
    supplier = await _supplier(access, supplier_id)
    open_order = await access.session.scalar(
        select(SupplyOrder.id)
        .where(SupplyOrder.supplier_id == supplier_id, SupplyOrder.status.in_(("draft", "queued")))
        .limit(1)
    )
    if open_order:
        raise AppError(
            409,
            "order_waiting",
            "An order to this supplier is waiting. Approve or discard it first.",
        )
    audit.record(access, "supplier.delete", target=supplier.id)
    await access.session.delete(supplier)


async def _supplier(access: Access, supplier_id: UUID) -> Supplier:
    found = await access.session.scalar(
        select(Supplier).where(Supplier.id == supplier_id).with_for_update()
    )
    if found is None:
        raise AppError(404, "not_found", "There is no such supplier.")
    return found


async def add_supply(access: Access, values: dict[str, Any], *, plans_on: bool) -> Supply:
    await check_plan(access, plans_on=plans_on)
    if (await access.session.scalar(select(func.count(Supply.id))) or 0) >= MOST_SUPPLIES:
        raise AppError(409, "too_many", f"You can have up to {MOST_SUPPLIES} supplies.")
    supply = Supply(tenant_id=access.tenant_id, created_by=access.user_id)
    await _fill(access, supply, values)
    access.session.add(supply)
    await access.session.flush()
    audit.record(access, "supply.create", target=supply.id, changes={"every": supply.every})
    return supply


async def change_supply(
    access: Access, supply_id: UUID, values: dict[str, Any], *, plans_on: bool
) -> Supply:
    """An order already waiting keeps what it says."""
    await check_plan(access, plans_on=plans_on)
    supply = await _supply(access, supply_id)
    await _fill(access, supply, values)
    await access.session.flush()
    audit.record(access, "supply.update", target=supply.id, changes={"every": supply.every})
    return supply


async def delete_supply(access: Access, supply_id: UUID) -> None:
    supply = await _supply(access, supply_id)
    audit.record(access, "supply.delete", target=supply.id)
    await access.session.delete(supply)


async def _supply(access: Access, supply_id: UUID) -> Supply:
    found = await access.session.scalar(
        select(Supply).where(Supply.id == supply_id).with_for_update()
    )
    if found is None:
        raise AppError(404, "not_found", "There is no such supply.")
    return found


async def _fill(access: Access, supply: Supply, values: dict[str, Any]) -> None:
    """`next_on` is the day the owner chose. The days after it are counted from it."""
    await _supplier(access, values["supplier_id"])
    chosen, rhythm = values["next_on"], (values["every"], values["every_count"])
    same = chosen == supply.next_on and rhythm == (supply.every, supply.every_count)
    if chosen is not None and not same:
        if chosen <= await _today(access):
            raise AppError(422, "day_passed", "Choose a day after today for the next order.")
        supply.starts_on = chosen
    if chosen is None:
        supply.starts_on = None
    for name, value in values.items():
        setattr(supply, name, value)


# Orders


async def orders(access: Access) -> list[Order]:
    """Those waiting first, then the latest others."""
    waiting = SupplyOrder.status == "draft"
    query = select(SupplyOrder).order_by(SupplyOrder.created_at.desc(), SupplyOrder.id.desc())
    found = [
        *await access.session.scalars(query.where(waiting)),
        *await access.session.scalars(query.where(~waiting).limit(SHOWN)),
    ]
    return await _described(access, found)


async def get_order(access: Access, order_id: UUID) -> Order:
    return (await _described(access, [await _order(access, order_id)]))[0]


async def _order(access: Access, order_id: UUID) -> SupplyOrder:
    found = await access.session.scalar(
        select(SupplyOrder).where(SupplyOrder.id == order_id).with_for_update()
    )
    if found is None:
        raise AppError(404, "not_found", "There is no such order.")
    return found


async def _draft(access: Access, order_id: UUID) -> SupplyOrder:
    order = await _order(access, order_id)
    if order.status != "draft":
        raise AppError(409, "already_decided", "This order was already approved or discarded.")
    return order


async def create_order(
    access: Access, supplier_id: UUID, lines: Sequence[Line], note: str | None, *, plans_on: bool
) -> UUID:
    await check_plan(access, plans_on=plans_on)
    supplier = await _supplier(access, supplier_id)
    waiting = await access.session.scalar(
        select(func.count(SupplyOrder.id)).where(SupplyOrder.status == "draft")
    )
    if (waiting or 0) >= WAITING_MOST:
        raise AppError(409, "too_many", "Too many orders are waiting. Decide some of them first.")
    order = await _save(access, supplier, lines, source="manual", note=note)
    audit.record(access, "supply_order.create", target=order.id, changes={"lines": len(lines)})
    return order.id


async def change_order(
    access: Access, order_id: UUID, lines: Sequence[Line], note: str | None, *, plans_on: bool
) -> None:
    await check_plan(access, plans_on=plans_on)
    order = await _draft(access, order_id)
    order.note = note
    for old in await _lines(access, [order_id]):
        await access.session.delete(old)
    await access.session.flush()
    await _add_lines(access, order, lines)
    audit.record(access, "supply_order.update", target=order.id, changes={"lines": len(lines)})


async def discard(access: Access, order_id: UUID) -> None:
    order = await _draft(access, order_id)
    order.status = "discarded"
    audit.record(access, "supply_order.discard", target=order.id)


async def approve(access: Access, order_id: UUID, seen: str, *, plans_on: bool) -> None:
    """The owner's yes. By email, it is sent; otherwise they say they have placed it."""
    await check_plan(access, plans_on=plans_on)
    order = await _draft(access, order_id)
    [found] = await _described(access, [order])
    if found.seen != seen:
        raise AppError(
            409, "order_changed", "This order changed since you opened it. Check it and try again."
        )
    if found.order_by == "email":
        await _check_email(access)
    order.supplier_name = found.supplier_name
    order.order_by, order.contact = found.order_by, found.contact
    order.approved_by, order.approved_at = access.user_id, func.now()
    if found.order_by == "email":
        order.subject, order.body = found.subject, found.text
        order.status = "queued"
        await outbox.enqueue_supply_order(access.session, access.tenant_id, order_id)
    else:
        order.status, order.ordered_at = "ordered", func.now()
    audit.record(
        access,
        "supply_order.approve",
        target=order_id,
        changes={"order_by": found.order_by, "lines": len(found.lines)},
    )
    await access.session.flush()


async def _check_email(access: Access) -> None:
    if not await can_email(access):
        raise AppError(
            409,
            "email_needed",
            "Add your business's email address in Settings first, so the supplier can answer you.",
        )
    # One at a time for each business, so two at once can't both be the last one allowed.
    await access.session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"orders:{access.tenant_id}", 0)))
    )
    today = await access.session.scalar(
        select(func.count(SupplyOrder.id)).where(
            SupplyOrder.order_by == "email",
            SupplyOrder.approved_at > func.now() - timedelta(days=1),
        )
    )
    if (today or 0) >= EMAILS_PER_DAY:
        raise AppError(
            429,
            "too_many_orders",
            f"{EMAILS_PER_DAY} orders went out by email in the last day. Try again tomorrow.",
        )


async def _save(
    access: Access, supplier: Supplier, lines: Sequence[Line], *, source: str, note: str | None
) -> SupplyOrder:
    order = SupplyOrder(
        tenant_id=access.tenant_id,
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        source=source,
        note=note,
        created_by=access.user_id,
    )
    access.session.add(order)
    await access.session.flush()
    await _add_lines(access, order, lines)
    return order


async def _add_lines(access: Access, order: SupplyOrder, lines: Sequence[Line]) -> None:
    listed = {line.supply_id for line in lines if line.supply_id}
    known = set(
        await access.session.scalars(
            select(Supply.id).where(Supply.id.in_(listed), Supply.supplier_id == order.supplier_id)
        )
    )
    for position, line in enumerate(lines):
        access.session.add(
            SupplyOrderLine(
                tenant_id=access.tenant_id,
                order_id=order.id,
                # One deleted, or moved to another supplier, since the page was opened is kept as
                # words only.
                supply_id=line.supply_id if line.supply_id in known else None,
                position=position,
                name=line.name,
                quantity=line.quantity,
                unit=line.unit,
                link=line.link,
            )
        )
    await access.session.flush()


async def _lines(access: Access, order_ids: Sequence[UUID]) -> Sequence[SupplyOrderLine]:
    found = await access.session.scalars(
        select(SupplyOrderLine)
        .where(SupplyOrderLine.order_id.in_(order_ids))
        .order_by(SupplyOrderLine.order_id, SupplyOrderLine.position)
    )
    return found.all()


async def _described(access: Access, found: Sequence[SupplyOrder]) -> list[Order]:
    profile = await _profile(access)
    known = {s.id: s for s in await suppliers(access)}
    lines: dict[UUID, list[SupplyOrderLine]] = {order.id: [] for order in found}
    for line in await _lines(access, list(lines)):
        lines[line.order_id].append(line)
    made = []
    for order in found:
        supplier = known.get(order.supplier_id) if order.supplier_id else None
        account = supplier.account_number if supplier else None
        if order.status != "draft" or supplier is None:
            made.append(
                Order(
                    order,
                    order.supplier_name,
                    order.order_by,
                    order.contact,
                    account,
                    lines[order.id],
                    order.subject,
                    order.body,
                    None,
                )
            )
            continue
        contact = {"email": supplier.email, "phone": supplier.phone, "online": supplier.website}[
            supplier.order_by
        ]
        subject, text = _write(profile, supplier, lines[order.id], order.note)
        links = [line.link for line in lines[order.id]]
        everything = json.dumps([supplier.order_by, contact, subject, text, links])
        by_email = supplier.order_by == "email"
        made.append(
            Order(
                order,
                supplier.name,
                supplier.order_by,
                contact,
                account,
                lines[order.id],
                subject if by_email else None,
                text if by_email else None,
                hashlib.sha256(everything.encode()).hexdigest(),
            )
        )
    return made


def _write(
    profile: BusinessProfile, supplier: Supplier, lines: Sequence[SupplyOrderLine], note: str | None
) -> tuple[str, str]:
    """The email. Every word of it comes from stored records."""
    business = " ".join(profile.display_name.split())
    parts = [f"Hello {supplier.name},", f"{business} would like to order:"]
    parts.append(
        "\n".join(
            f"- {line.name}: {quantity(line.quantity)}{f' {line.unit}' if line.unit else ''}"
            for line in lines
        )
    )
    if note:
        parts.append(note)
    details = []
    if supplier.account_number:
        details.append(f"Our account number with you: {supplier.account_number}")
    stored = profile.address or {}
    names = ("street", "unit", "city", "region", "postal_code", "country")
    if address := ", ".join(str(stored[n]) for n in names if stored.get(n)):
        details.append(f"Our address: {address}")
    if profile.phone:
        details.append(f"Our phone: {phone(profile.phone)}")
    if details:
        parts.append("\n".join(details))
    parts.append(
        "Please reply to this email to confirm the order, with the price and when it will arrive."
    )
    parts.append(business)
    return f"Order from {business}", "\n\n".join(parts)


# Background work


async def prepare_due(database: Database, tenant_id: UUID, *, plans_on: bool) -> None:
    """One draft for each supplier with something due, and each supply's next day is set. A supply
    already on an order that is waiting isn't added again: the owner hasn't decided that one yet."""
    async with CallerLine(database, tenant_id).open("member") as access:
        if not (await included(access, plans_on=plans_on)).allowed:
            return  # still due when the business is on a plan that has them
        session, today = access.session, await _today(access)
        due = (
            await session.scalars(
                select(Supply)
                .where(Supply.next_on <= today)
                .order_by(func.lower(Supply.name), Supply.id)
                .with_for_update()
            )
        ).all()
        waiting = set(
            await session.scalars(
                select(SupplyOrderLine.supply_id)
                .join(SupplyOrder, SupplyOrder.id == SupplyOrderLine.order_id)
                .where(SupplyOrder.status == "draft", SupplyOrderLine.supply_id.is_not(None))
            )
        )
        wanted: dict[UUID, list[Line]] = {}
        for supply in due:
            assert supply.every and supply.every_count and supply.starts_on  # noqa: S101 - checked by the database
            supply.next_on = next_day(supply.every, supply.every_count, supply.starts_on, today)
            if supply.id not in waiting:
                line = Line(supply.name, supply.quantity, supply.unit, supply.link, supply.id)
                wanted.setdefault(supply.supplier_id, []).append(line)
        for supplier in await suppliers(access):
            if supplier.id in wanted:
                await _save(access, supplier, wanted[supplier.id], source="schedule", note=None)
    log.info("supply_orders_prepared", orders=len(wanted))


async def send(
    database: Database,
    mailer: TransactionalMailer,
    tenant_id: UUID,
    order_id: UUID,
    *,
    last_try: bool,
) -> None:
    try:
        await _send(database, mailer, tenant_id, order_id)
    except Exception:
        if last_try:
            async with CallerLine(database, tenant_id).open("member") as access:
                order = await _order(access, order_id)
                if order.status == "queued":
                    order.status = "failed"
        raise


async def _send(
    database: Database, mailer: TransactionalMailer, tenant_id: UUID, order_id: UUID
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        order = await access.session.scalar(
            select(SupplyOrder).where(SupplyOrder.id == order_id).with_for_update()
        )
        if order is None or order.status != "queued":
            return
        assert order.contact and order.subject and order.body  # noqa: S101 - checked by the database
        profile = await _profile(access)
        await mailer.send(
            to=order.contact,
            subject=order.subject,
            text=order.body,
            idempotency_key=f"supply-order-{order_id}",
            sender_name=" ".join(profile.display_name.split()),
            reply_to=profile.email,
        )
        order.status, order.ordered_at = "ordered", func.now()
    log.info("supply_order_sent")
