"""How a service's stored price applies to a job of a given size.

Prices per unit (a rate per square foot, room or window, with an optional minimum) and prices by
size (bands such as "up to 1,000 sq ft: $225") are worked out here, from the stored record and the
size the caller or owner gives. The assistant never does the arithmetic itself, and a job larger
than the biggest band is left for the owner to price.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from typing import Any

from app.errors import AppError
from app.models import Service

SIZED = frozenset({"per_unit", "tiered"})
MAX_SIZE = Decimal(99_999)  # a quote line's quantity can't be larger
MAX_TIERS = 10
STEP = Decimal("0.01")


@dataclass(frozen=True)
class Priced:
    description: str
    quantity: Decimal
    unit_price_cents: int

    @property
    def total_cents(self) -> int:
        return int((self.quantity * self.unit_price_cents).quantize(1, ROUND_HALF_UP))


def size_of(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(STEP, ROUND_HALF_UP)


def tiers(service: Service) -> list[tuple[int, int]]:
    return [(int(t["up_to"]), int(t["price_minor"])) for t in service.price_tiers or []]


def stored_prices(service: Service) -> set[int]:
    """Unit prices a quote line may carry without being marked as a price exception."""
    if service.price_type == "tiered":
        return {price for _, price in tiers(service)}
    found = {service.price_minor, service.minimum_minor}
    return {price for price in found if price is not None}


def price_for(service: Service, size: Decimal) -> Priced | None:
    """The quote line for a job of `size`, in the service's unit. None when the stored record
    doesn't cover it: then the owner prices it."""
    unit = service.unit_name or ""
    if size <= 0 or size > MAX_SIZE:
        return None
    if service.price_type == "per_unit" and service.price_minor is not None:
        line = Priced(f"{service.name} (per {unit})", size, service.price_minor)
        minimum = service.minimum_minor
        if minimum is not None and line.total_cents < minimum:
            return Priced(
                f"{service.name} (minimum charge, {_num(size)} {unit})", Decimal(1), minimum
            )
        return line
    if service.price_type == "tiered":
        for up_to, price in tiers(service):
            if size <= up_to:
                return Priced(f"{service.name}, up to {up_to:,} {unit}", Decimal(1), price)
    return None


def check(service: Service) -> None:
    """Refuses a price record that doesn't make sense, and clears fields its type doesn't use."""
    kind = service.price_type
    if kind != "per_unit":
        service.minimum_minor = None
    if kind not in SIZED:
        service.unit_name = None
    if kind != "tiered":
        service.price_tiers = None
    if kind == "quote_only":
        if service.price_minor is not None:
            raise AppError(
                422, "price_not_allowed", "A quote-only service can't have a price. Remove it."
            )
        return
    if kind in SIZED and not service.unit_name:
        raise AppError(
            422, "unit_required", "Say what you count for this price, like sq ft or room."
        )
    if kind == "tiered":
        service.price_minor = None
        _check_tiers(service)
        return
    if service.price_minor is None:
        message = "Enter a rate." if kind == "per_unit" else "Enter a price, or choose quote only."
        raise AppError(422, "price_required", message)


def _check_tiers(service: Service) -> None:
    # A change request may carry the bands as models rather than plain values.
    given = [t.model_dump() if hasattr(t, "model_dump") else t for t in service.price_tiers or []]
    if not 1 <= len(given) <= MAX_TIERS:
        raise AppError(422, "tiers_required", f"Give between 1 and {MAX_TIERS} sizes and prices.")
    sizes = [int(t["up_to"]) for t in given]
    if any(later <= earlier for earlier, later in pairwise(sizes)):
        raise AppError(
            422, "tiers_out_of_order", "List the sizes from smallest to largest, each bigger."
        )
    # Kept in one shape, whatever was sent.
    service.price_tiers = [
        {"up_to": int(t["up_to"]), "price_minor": int(t["price_minor"])} for t in given
    ]


def describe(service: Service) -> dict[str, Any]:
    """The stored price in words, for the assistant. Only for prices marked shareable."""
    cur = service.currency
    if service.price_type == "per_unit" and service.price_minor is not None:
        facts: dict[str, Any] = {
            "price": f"{_money(service.price_minor)} {cur} per {service.unit_name}",
            "meaning": f"a rate: the price depends on how many {service.unit_name} the job is. "
            "Ask the caller, then give that `size` to get the price for the job.",
        }
        if service.minimum_minor is not None:
            facts["minimum_charge"] = f"{_money(service.minimum_minor)} {cur}"
        return facts
    if service.price_type == "tiered":
        return {
            "prices_by_size": [
                f"up to {up_to:,} {service.unit_name}: {_money(price)} {cur}"
                for up_to, price in tiers(service)
            ],
            "meaning": f"a price by size, in {service.unit_name}. Ask the caller the size, then "
            "give that `size` to get the price for the job. Larger jobs are priced by the owner.",
        }
    assert service.price_minor is not None  # noqa: S101 - quote_only never reaches here
    meaning = {"fixed": "fixed price", "starting_at": "starting price", "hourly": "per hour"}
    return {
        "price": f"{_money(service.price_minor)} {cur}",
        "meaning": meaning[service.price_type],
    }


def for_size(service: Service, size: Decimal) -> dict[str, Any]:
    """The price of a job of `size`, worked out from the stored record."""
    priced = price_for(service, size)
    if priced is None:
        return {
            "price_for_job": None,
            "note": f"A job of {_num(size)} {service.unit_name} isn't covered by the stored "
            "prices, so the owner prices it. Say you need to check with the owner.",
        }
    return {
        "size": f"{_num(size)} {service.unit_name}",
        "price_for_job": f"{_money(priced.total_cents)} {service.currency}",
        "how": f"{priced.description}: {_num(priced.quantity)} x {_money(priced.unit_price_cents)}",
    }


def _money(cents: int) -> str:
    return f"{cents / 100:,.2f}"


def _num(value: Decimal) -> str:
    return f"{value.normalize():,f}"  # 1000.00 as 1,000 and 2.50 as 2.5
