"""Daily limits on what paid models may cost, for one business and for the whole platform.

The most a call can cost is held before it starts and replaced by the real cost afterwards.
Two calls at once therefore cannot both pass a limit with room for one, and a crash in between
leaves the held amount counted. Days are UTC. A business
on a plan has that plan's limit in place of the site's setting.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert

from app.auth.tenancy import Access
from app.config import Settings
from app.errors import AppError
from app.integrations.ports import Charge
from app.models import PlatformSpend, TenantSpend, UsageEvent
from app.services import plans

log = structlog.get_logger()


@dataclass(frozen=True)
class Limits:
    business_micros: int
    platform_micros: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "Limits":
        return cls(
            int(settings.llm_tenant_daily_spend_limit_usd * Decimal(1_000_000)),
            int(settings.llm_daily_spend_limit_usd * Decimal(1_000_000)),
        )


LOW = 0.8  # of the site's daily limit: the operator is told


@dataclass(frozen=True)
class Hold:
    day: date
    micros: int


async def reserve(access: Access, most: int, limits: Limits) -> Hold:
    hold = Hold(datetime.now(UTC).date(), most)
    if most == 0:
        return hold
    business = {"tenant_id": access.tenant_id}
    limit = await plans.daily_ai_limit(access.session, limits.business_micros)
    if await _add(access, TenantSpend, business, hold, limit) is None:
        log.warning("spending_limit", scope="business")
        raise AppError(
            429,
            "spending_limit",
            "Your assistant has reached today's limit. It can reply again after midnight UTC.",
        )
    total = await _add(access, PlatformSpend, {}, hold, limits.platform_micros)
    if total is None:
        log.error("spending_limit", scope="platform")
        raise AppError(
            503,
            "platform_limit",
            "The assistant service has reached its limit for today. Try again after midnight UTC.",
        )
    if total - hold.micros < LOW * limits.platform_micros <= total:
        log.warning("spending_low", scope="platform")
    return hold


async def settle(
    access: Access,
    hold: Hold,
    charges: Sequence[Charge],
    *,
    provider: str,
    source: UUID | None,
    kind: str = "conversation",
) -> None:
    """Replace the held amount with the real cost and record what it was for."""
    if hold.micros == 0 and not charges:
        return
    change = sum(charge.cost_micros for charge in charges) - hold.micros
    for table in (TenantSpend, PlatformSpend):  # the same order as `reserve`, to avoid deadlock
        await access.session.execute(
            update(table)
            .where(table.day == hold.day)
            .values(cost_micros=table.cost_micros + change)
            .execution_options(synchronize_session=False)
        )
    access.session.add_all(
        UsageEvent(
            tenant_id=access.tenant_id,
            provider=provider,
            model=charge.model,
            metric=charge.metric,
            quantity=charge.quantity,
            unit_cost_micros=charge.unit_cost_micros,
            cost_micros=charge.cost_micros,
            source_type=kind,
            source_id=source,
        )
        for charge in charges
    )


async def _add(
    access: Access,
    table: type[TenantSpend] | type[PlatformSpend],
    key: dict[str, Any],
    hold: Hold,
    limit: int,
) -> int | None:
    """Add to the day's total, and give it, unless that would pass the limit. One statement, so
    no race."""
    if hold.micros > limit:
        return None
    total = table.cost_micros + hold.micros
    return await access.session.scalar(
        insert(table)
        .values(**key, day=hold.day, cost_micros=hold.micros)
        .on_conflict_do_update(
            index_elements=[*key, "day"],
            set_={"cost_micros": total, "updated_at": func.now()},
            where=total <= limit,
        )
        .returning(table.cost_micros)
    )
