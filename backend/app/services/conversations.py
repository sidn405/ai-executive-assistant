"""Stored conversations. Each person sees only those they started."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select, update

from app.agents.tools import CALL_TOOLS, OWNER_TOOLS, TOOLS
from app.auth.tenancy import Access
from app.errors import AppError
from app.integrations.ports import Block
from app.models import Conversation, Message

LIST_LIMIT = 50
# Every reply sends the whole conversation again, so a long one gets slow and costly.
MAX_MESSAGES = 100
TITLE_LENGTH = 60


@dataclass
class Line:
    """What one side said, for display."""

    role: str
    text: str
    lookups: list[str] = field(default_factory=list)
    cut_short: bool = False


async def create(access: Access) -> Conversation:
    conversation = Conversation(tenant_id=access.tenant_id, user_id=access.user_id)
    access.session.add(conversation)
    await access.session.flush()
    return conversation


async def recent(access: Access) -> Sequence[Conversation]:
    """Newest first, leaving out those that never got a reply."""
    return (
        await access.session.scalars(
            select(Conversation)
            .where(
                Conversation.user_id == access.user_id,
                Conversation.title.is_not(None),
                Conversation.channel == "dashboard",  # not their calls on the owner's line
            )
            .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
            .limit(LIST_LIMIT)
        )
    ).all()


async def transcript(access: Access, conversation_id: UUID) -> list[Line]:
    """Only words and the names of lookups. Thinking and raw results stay on the server."""
    if not await _mine(access, conversation_id):
        raise not_found()
    lines: list[Line] = []
    for message in await _messages(access, conversation_id):
        text = "\n\n".join(b["text"] for b in message.content if b["type"] == "text")
        if message.role == "user":
            if text:
                lines.append(Line("user", text))
            continue
        if lines[-1].role != "assistant":
            lines.append(Line("assistant", ""))
        line = lines[-1]
        # The last message is the answer. Words before a lookup are remarks such as "Let me check".
        line.text = text
        for block in message.content:
            if block["type"] == "tool_use" and (label := lookup_label(block["name"])):
                if label not in line.lookups:
                    line.lookups.append(label)
        line.cut_short = message.stop_reason == "cut_short"
    return lines


def lookup_label(tool_key: str) -> str | None:
    tool = TOOLS.get(tool_key) or OWNER_TOOLS.get(tool_key) or CALL_TOOLS.get(tool_key)
    return tool.label if tool else None


async def claim(access: Access, conversation_id: UUID, *, seconds: float) -> list[Block]:
    """Reserve the conversation for one reply and return its history."""
    now = datetime.now(UTC)
    claimed = await access.session.scalar(
        update(Conversation)
        .where(
            Conversation.id == conversation_id,
            Conversation.user_id == access.user_id,
            or_(Conversation.busy_until.is_(None), Conversation.busy_until < now),
        )
        .values(busy_until=now + timedelta(seconds=seconds))
        .returning(Conversation.id)
    )
    if claimed is None:
        if not await _mine(access, conversation_id):
            raise not_found()
        raise AppError(409, "reply_in_progress", "Wait for the current reply to finish.")
    messages = await _messages(access, conversation_id)
    if len(messages) >= MAX_MESSAGES:
        raise AppError(
            409, "conversation_full", "This conversation is very long. Start a new one to continue."
        )
    return [{"role": message.role, "content": message.content} for message in messages]


async def finish(access: Access, conversation_id: UUID, turn: Sequence[Block], stop: str) -> None:
    """Store a question together with its complete reply, and free the conversation."""
    last = await access.session.scalar(
        select(func.max(Message.sequence)).where(Message.conversation_id == conversation_id)
    )
    access.session.add_all(
        Message(
            tenant_id=access.tenant_id,
            conversation_id=conversation_id,
            sequence=number,
            role=message["role"],
            content=storable(message["content"]),
            stop_reason=stop if message is turn[-1] else None,
        )
        for number, message in enumerate(turn, start=(last or 0) + 1)
    )
    question = " ".join(turn[0]["content"][0]["text"].split())
    title = question if len(question) <= TITLE_LENGTH else f"{question[: TITLE_LENGTH - 1]}…"
    await access.session.execute(
        update(Conversation)
        .where(Conversation.id == conversation_id)
        .values(busy_until=None, title=func.coalesce(Conversation.title, title))
    )


async def release(access: Access, conversation_id: UUID) -> None:
    await access.session.execute(
        update(Conversation).where(Conversation.id == conversation_id).values(busy_until=None)
    )


def storable(value: Any) -> Any:
    """Without null characters, which PostgreSQL refuses and a model can produce."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [storable(item) for item in value]
    if isinstance(value, dict):
        return {key: storable(item) for key, item in value.items()}
    return value


def not_found() -> AppError:
    return AppError(404, "not_found", "That conversation was not found.")


async def _mine(access: Access, conversation_id: UUID) -> bool:
    found = await access.session.scalar(
        select(Conversation.id).where(
            Conversation.id == conversation_id, Conversation.user_id == access.user_id
        )
    )
    return found is not None


async def _messages(access: Access, conversation_id: UUID) -> Sequence[Message]:
    return (
        await access.session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.sequence)
        )
    ).all()
