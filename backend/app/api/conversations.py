import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.api.fields import Input, LongText
from app.api.payments import pay_links
from app.auth.dependencies import AppSettings, Limiter
from app.auth.rate_limit import CHAT
from app.auth.tenancy import CurrentBusiness
from app.dependencies import Resources
from app.services import conversations as service
from app.services import turns
from app.services.spending import Limits

router = APIRouter(prefix="/conversations", tags=["conversations"])


class Conversation(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str | None
    updated_at: datetime


class Line(BaseModel):
    role: Literal["user", "assistant"]
    text: str
    lookups: list[str] = Field(description="What the assistant looked up, as shown to the owner")
    cut_short: bool


class NewMessage(Input):
    text: Annotated[LongText, StringConstraints(min_length=1)]


@router.get("")
async def list_conversations(current: CurrentBusiness) -> list[Conversation]:
    async with current.open("member") as access:
        return [
            Conversation.model_validate(c, from_attributes=True)
            for c in await service.recent(access)
        ]


@router.post("", status_code=201)
async def create_conversation(current: CurrentBusiness, limiter: Limiter) -> Conversation:
    await limiter.hit(CHAT, str(current.user_id))
    async with current.open("member") as access:
        return Conversation.model_validate(await service.create(access), from_attributes=True)


@router.get("/{conversation_id}/messages")
async def get_messages(conversation_id: UUID, current: CurrentBusiness) -> list[Line]:
    async with current.open("member") as access:
        return [
            Line.model_validate(line, from_attributes=True)
            for line in await service.transcript(access, conversation_id)
        ]


@router.post(
    "/{conversation_id}/messages",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def send_message(
    conversation_id: UUID,
    body: NewMessage,
    request: Request,
    current: CurrentBusiness,
    limiter: Limiter,
    settings: AppSettings,
) -> StreamingResponse:
    await limiter.hit(CHAT, str(current.user_id))
    resources: Resources = request.app.state.resources
    turn = await turns.prepare(
        current,
        resources.model,
        Limits.from_settings(settings),
        conversation_id,
        body.text,
        embedder=resources.embedder,
        pay_links=pay_links(request, settings),
    )
    events = turns.start(turn, resources.running)

    async def lines() -> AsyncIterator[str]:
        async for event in events:
            yield f"event: {event.name}\ndata: {json.dumps(event.data)}\n\n"

    return StreamingResponse(
        lines(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )
