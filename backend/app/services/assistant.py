"""The assistant's settings and what it is allowed to do."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select

from app.agents.instructions import (
    PLACEHOLDER,
    Channel,
    Instructions,
    assemble,
    assemble_for_outbound,
    assemble_for_owner,
    opening,
)
from app.agents.tools import TOOLS, Mode, Tool, effective_mode
from app.auth.tenancy import Access
from app.errors import AppError
from app.models import Assistant, AssistantPermission, BusinessProfile
from app.services import answering, audit, lookups, outbound_calls

DEFAULT_NAME = "Ava"
# Voice accents that make sense for each language. Phase 2 matches them to real voices.
ACCENTS = {
    "en-US": ("american", "british", "australian", "indian"),
    "es-US": ("mexican", "caribbean", "castilian"),
}


@dataclass(frozen=True)
class Settings:
    assistant: Assistant
    opening: str


async def get_settings(access: Access) -> Settings:
    assistant, profile = await _load(access)
    return Settings(assistant, opening(assistant, profile))


async def get_instructions(
    access: Access, channel: Channel = "dashboard", conversation_id: UUID | None = None
) -> Instructions:
    if channel == "owner":
        facts = await lookups.business_hours(access)
        return assemble_for_owner(*await _load(access), facts["local_time_now"])
    if channel == "outbound":
        call = await outbound_calls.on_conversation(access, conversation_id)
        if call is None:
            raise AppError(409, "no_such_call", "Nothing is on record about this call.")
        # Without what is only for people who call in.
        left_out = ("spam_screening", "now")
        rules = {k: v for k, v in (await call_handling(access)).items() if k not in left_out}
        return assemble_for_outbound(*await _load(access), rules, call.purpose, call.objective)
    handling = await call_handling(access) if channel == "phone" else None
    return assemble(*await _load(access), channel, handling)


async def call_handling(access: Access) -> dict[str, str]:
    """What the answering rules mean for a call at this moment."""

    rules = await answering.get_rules(access)
    open_now = await answering.open_now(access)
    closed = open_now is False
    handling = {
        "open_now": "unknown: no opening hours set"
        if open_now is None
        else "yes"
        if open_now
        else "no",
        "transfers_available_now": "yes"
        if rules.transfers_now(open_now)
        else "only_in_an_emergency"
        if rules.transfers_now(open_now, emergency=True)
        else "no",
        "spam_screening": "on" if rules.screen_spam else "off",
    }
    if closed and rules.after_hours == "message_only":
        handling["now"] = (
            "The business is closed. Say so, give the opening hours if asked, and take a "
            "message. Do not answer other questions."
        )
        if handling["transfers_available_now"] == "only_in_an_emergency":
            handling["now"] += " An emergency can still be put through."
    return handling


async def update_settings(access: Access, *, version: int, values: dict[str, Any]) -> Settings:
    assistant, profile = await _load(access, lock=True)
    if assistant.version != version:
        raise AppError(
            409,
            "changed_elsewhere",
            "Someone else saved changes first. Reload the page to see them, then try again.",
        )
    for field, value in values.items():
        setattr(assistant, field, value)
    if assistant.voice_accent and assistant.voice_accent not in ACCENTS[assistant.language]:
        raise AppError(422, "accent_mismatch", "That accent isn't available in this language.")
    if re.search(r"[{}]", PLACEHOLDER.sub("", assistant.greeting or "")):
        raise AppError(
            422,
            "unknown_placeholder",
            "In the greeting, use curly brackets only for {business} and {assistant}.",
        )
    assistant.version = version + 1
    audit.record(
        access, "assistant.update", target=assistant.id, changes={"fields": sorted(values)}
    )
    await access.session.flush()
    return Settings(assistant, opening(assistant, profile))


async def get_permissions(access: Access) -> list[tuple[Tool, Mode]]:
    stored = await _stored_permissions(access)
    return [(tool, effective_mode(tool, stored)) for tool in TOOLS.values()]


async def set_permissions(access: Access, modes: Mapping[str, Mode]) -> list[tuple[Tool, Mode]]:
    """Replace all choices. A tool that is left out returns to its default."""
    for key, mode in modes.items():
        tool = TOOLS.get(key)
        if tool is None:
            raise AppError(422, "unknown_tool", "That permission doesn't exist.")
        if mode not in tool.modes:
            if "ask" in tool.modes:
                detail = f"“{tool.label}” always needs your approval."
            else:
                detail = f"“{tool.label}” can only be on or off."
            raise AppError(422, "mode_not_allowed", detail)

    assistant, _ = await _load(access, lock=True)  # two saves at once take turns
    before = await get_permissions_by_key(access)
    await access.session.execute(delete(AssistantPermission))
    access.session.add_all(
        AssistantPermission(
            tenant_id=access.tenant_id, assistant_id=assistant.id, tool_key=key, mode=mode
        )
        for key, mode in modes.items()
    )
    await access.session.flush()
    after = await get_permissions_by_key(access)
    changed = {
        key: {"from": before[key], "to": mode} for key, mode in after.items() if before[key] != mode
    }
    audit.record(access, "assistant.permissions", target=assistant.id, changes=changed)
    return await get_permissions(access)


async def get_permissions_by_key(access: Access) -> dict[str, Mode]:
    return {tool.key: mode for tool, mode in await get_permissions(access)}


async def _load(access: Access, *, lock: bool = False) -> tuple[Assistant, BusinessProfile]:
    query = select(Assistant)
    if lock:
        query = query.with_for_update()
    assistant = (await access.session.scalars(query)).one()
    return assistant, (await access.session.scalars(select(BusinessProfile))).one()


async def _stored_permissions(access: Access) -> dict[str, str]:
    rows = await access.session.execute(
        select(AssistantPermission.tool_key, AssistantPermission.mode)
    )
    return {key: mode for key, mode in rows}
