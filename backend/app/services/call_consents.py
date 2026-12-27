"""Who agreed to calls from the assistant, and who wants none.

Consent belongs to a phone number. An AI voice counts as an artificial one, so nobody is called
without a record that they agreed. Someone who says "stop calling" on a call, or presses 9, is
taken off at once and anything waiting for them is dropped. Rows are never deleted.

After that only an owner can record a new agreement, by saying that the customer has agreed again
since. The numbers themselves are never logged or audited: only their last digits.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import CallConsent, Customer, CustomerContact, OutboundCall
from app.services import audit
from app.services.customers import ending

log = structlog.get_logger()

State = Literal["not_asked", "agreed", "removed", "stopped"]
SHOWN = 500
# Where a customer can be: calling hours are theirs, and the rules checked here are the US's.
ZONES = (
    "America/New_York",
    "America/Chicago",
    "America/Denver",
    "America/Phoenix",
    "America/Los_Angeles",
    "America/Anchorage",
    "Pacific/Honolulu",
    "America/Puerto_Rico",
)
# Area codes of +1 numbers that aren't in the US (Canada and the Caribbean), or that cost extra.
NOT_US = frozenset(
    re.findall(
        r"\d+",
        "204 226 236 249 250 257 263 289 306 343 354 365 367 368 382 387 403 416 418 428 431 437 "
        "438 450 460 468 474 506 514 519 548 579 581 584 587 600 604 613 639 647 672 683 705 709 "
        "742 753 778 780 782 807 819 825 867 873 879 902 905 942 "
        "242 246 264 268 284 345 441 473 649 658 664 721 758 767 784 809 829 849 868 869 876 "
        "900 976",
    )
)
US = re.compile(r"^\+1([2-9]\d\d)[2-9]\d{6}$")


@dataclass(frozen=True)
class Person:
    customer_id: UUID
    name: str | None
    number: str
    state: State
    how: str | None
    timezone: str | None
    agreed_at: datetime | None
    ended_at: datetime | None


def in_us(number: str) -> bool:
    found = US.match(number)
    return found is not None and found[1] not in NOT_US


def _state(row: CallConsent | None) -> State:
    if row is None:
        return "not_asked"
    if row.status == "agreed":
        return "agreed"
    return "removed" if row.ended_by == "business" else "stopped"


async def people(access: Access, q: str | None = None) -> list[Person]:
    """Customers' phone numbers, with what each agreed to. `q` is part of a name or number."""
    query = (
        select(Customer, CustomerContact.value, CallConsent)
        .join(CustomerContact, CustomerContact.customer_id == Customer.id)
        .outerjoin(CallConsent, CallConsent.number == CustomerContact.value)
        .where(CustomerContact.kind == "phone", Customer.merged_into_id.is_(None))
        .order_by(func.lower(Customer.display_name).nulls_last(), CustomerContact.value)
        .limit(SHOWN)
    )
    if q and (q := q.strip()):
        parts = [Customer.display_name.icontains(q, autoescape=True)]
        if digits := re.sub(r"\D", "", q):
            parts.append(CustomerContact.value.contains(digits))
        query = query.where(or_(*parts))
    return [
        Person(
            customer.id,
            customer.display_name,
            number,
            _state(row),
            row.how if row else None,
            row.timezone if row else None,
            row.agreed_at if row else None,
            row.ended_at if row else None,
        )
        for customer, number, row in (await access.session.execute(query)).all()
    ]


async def find(access: Access, number: str) -> CallConsent | None:
    found: CallConsent | None = await access.session.scalar(
        select(CallConsent)
        .where(CallConsent.number == number)
        .execution_options(populate_existing=True)
    )
    return found


async def record_agreed(
    access: Access, number: str, how: str, timezone: str, *, again: bool
) -> None:
    """`again`: the owner says that someone who had asked for no calls has agreed since."""
    if not in_us(number):
        raise AppError(422, "not_us", "The assistant can call only US phone numbers.")
    if not await access.session.scalar(
        select(CustomerContact.id).where(
            CustomerContact.kind == "phone", CustomerContact.value == number
        )
    ):
        raise AppError(422, "not_a_customer", "Only a customer's phone number can be added.")
    row = await _locked(access, number)
    if row is not None and row.ended_by == "customer":
        if access.role != "owner":
            raise AppError(
                403, "owner_only", "They asked for no calls. Only the owner can change that."
            )
        if not again:
            raise AppError(
                409,
                "asked_to_stop",
                "They asked for no more calls. Add them only if they have agreed again since.",
            )
    if row is None:
        row = CallConsent(tenant_id=access.tenant_id, number=number)
        access.session.add(row)
    row.status, row.ended_at, row.ended_by = "agreed", None, None
    row.how, row.timezone = how, timezone
    row.agreed_at, row.recorded_by = func.now(), access.user_id
    await access.session.flush()
    audit.record(
        access,
        "call_consent.agreed",
        target=row.id,
        changes={"ending": ending("phone", number), "again": again, "timezone": timezone},
    )


async def remove(access: Access, number: str) -> None:
    """Taken off by the business."""
    row = await _locked(access, number)
    if row is None:
        raise AppError(404, "not_found", "That number isn't on the list.")
    if row.status == "agreed":
        row.status, row.ended_at, row.ended_by = "ended", func.now(), "business"
        await _drop_waiting(access, number, "no_consent")
        audit.record(
            access,
            "call_consent.removed",
            target=row.id,
            changes={"ending": ending("phone", number)},
        )


async def customer_stops(access: Access, number: str) -> None:
    """The person on the phone wants no calls. Works for a number that never agreed to any."""
    await access.session.execute(
        insert(CallConsent)
        .values(
            tenant_id=access.tenant_id,
            number=number,
            status="ended",
            ended_at=func.now(),
            ended_by="customer",
        )
        .on_conflict_do_update(
            index_elements=["tenant_id", "number"],
            set_={
                "status": "ended",
                "ended_at": func.now(),
                "ended_by": "customer",
                "updated_at": func.now(),
            },
        )
    )
    await _drop_waiting(access, number, "opted_out")
    row = await find(access, number)
    audit.record(
        access,
        "call_consent.stopped",
        target=row.id if row else None,
        changes={"ending": ending("phone", number)},
        actor_type="system",
    )
    log.info("call_consent_stopped")


async def _drop_waiting(access: Access, number: str, reason: str) -> None:
    await access.session.execute(
        update(OutboundCall)
        .where(OutboundCall.number == number, OutboundCall.status.in_(("waiting", "approved")))
        .values(status="cancelled", reason=reason)
    )


async def _locked(access: Access, number: str) -> CallConsent | None:
    found: CallConsent | None = await access.session.scalar(
        select(CallConsent).where(CallConsent.number == number).with_for_update()
    )
    return found
