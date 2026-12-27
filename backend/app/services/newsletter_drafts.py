"""A newsletter or flyer drafted by the assistant from the business's records and the owner's wish.

It is given back to the owner to edit; nothing is saved or sent from here. Only prices the owner
marked as shareable are shown to the model. It counts towards the day's limit on cost.
"""

import json
from typing import Any

import structlog
from pydantic import ValidationError
from sqlalchemy import select

from app.agents.newsletters import DESCRIPTION, DRAFT_RULES, TOOL, Draft
from app.auth.tenancy import Access, OpensBusiness
from app.errors import AppError
from app.integrations.ports import (
    LanguageModel,
    ModelError,
    ModelReply,
    ModelRequest,
    ToolDefinition,
)
from app.models import BusinessProfile, Service
from app.services import lookups, newsletters, spending
from app.services.model_failures import FAILURES
from app.services.newsletters import Kind

log = structlog.get_logger()
TOOLS = [ToolDefinition(TOOL, DESCRIPTION, Draft.model_json_schema())]


async def _records(access: Access) -> dict[str, Any]:
    profile = (await access.session.scalars(select(BusinessProfile))).one()
    offered = await access.session.scalars(
        select(Service).where(Service.active).order_by(Service.name).limit(100)
    )
    services = []
    for service in offered.all():
        facts = await lookups.service_price(access, service.name)
        facts.pop("note", None)  # written for a conversation with a caller
        services.append({**facts, "description": service.description})
    hours = await lookups.business_hours(access)
    opening = hours["opening_hours"]
    return {
        "business": profile.display_name,
        "what_it_does": profile.description,
        "areas_served": profile.service_areas,
        "services": services,
        "opening_hours": None if opening == lookups.CHECK else opening,
        "today": hours["local_time_now"],
    }


async def draft(
    business: OpensBusiness,
    model: LanguageModel,
    limits: spending.Limits,
    kind: Kind,
    about: str,
    *,
    plans_on: bool,
) -> Draft:
    async with business.open("admin") as access:
        await newsletters.check_plan(access, plans_on=plans_on)
        request = ModelRequest(
            DRAFT_RULES,
            "<business_settings>\n"
            + json.dumps(await _records(access), ensure_ascii=False)
            + "\n</business_settings>",
            TOOLS,
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Draft a {kind}.\n<request>\n{about}\n</request>"}
                    ],
                }
            ],
        )
        hold = await spending.reserve(access, model.most_it_can_cost(request), limits)

    async def settle(reply: ModelReply | None) -> None:
        async with business.open("admin") as access:
            await spending.settle(
                access,
                hold,
                reply.charges if reply else [],
                provider=model.provider,
                source=None,
                kind="newsletter",
            )

    reply: ModelReply | None = None
    try:
        async for event in model.stream(request):
            if isinstance(event, ModelReply):
                reply = event
        if reply is None:
            raise ModelError("unavailable", may_have_cost=True)
        await settle(reply)
        uses = [b for b in reply.content if b["type"] == "tool_use" and b["name"] == TOOL]
        if reply.stop == "refusal" or len(uses) != 1:
            raise ModelError("unavailable", may_have_cost=True)
        made = Draft.model_validate(uses[0]["input"])
    except ModelError as error:
        if not error.may_have_cost:
            await settle(None)
        log.warning("newsletter_draft_failed", code=error.failure)
        raise AppError(502, f"assistant_{error.failure}", FAILURES[error.failure]) from error
    except ValidationError as error:
        log.warning("newsletter_draft_failed", code="unusable")
        raise AppError(502, "assistant_unavailable", FAILURES["unavailable"]) from error
    log.info("newsletter_drafted", kind=kind)
    return made
