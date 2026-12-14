"""A model that follows a script, and a reader for streamed replies."""

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from httpx import Response

from app.integrations.ports import (
    Block,
    Charge,
    ModelError,
    ModelReply,
    ModelRequest,
    Stop,
    TextDelta,
)
from tests.browser import Auth
from tests.shop import Shop


def says(text: str, stop: Stop = "end", cost: int = 0) -> ModelReply:
    return ModelReply([{"type": "text", "text": text}], stop, charge(cost))


def uses(tool: str, *, cost: int = 0, stop: Stop = "tool_use", **arguments: Any) -> ModelReply:
    block = {"type": "tool_use", "id": f"use_{tool}", "name": tool, "input": arguments}
    return ModelReply([{"type": "thinking", "signature": "s"}, block], stop, charge(cost))


def charge(cost: int) -> list[Charge]:
    return [Charge("test-model", "output_tokens", cost, Decimal(1))] if cost else []


@dataclass
class ScriptedModel:
    script: Sequence[ModelReply | Exception]
    most: int = 0
    pause: asyncio.Event | None = None
    provider: str = "scripted"
    requests: list[ModelRequest] = field(default_factory=list)

    def most_it_can_cost(self, request: ModelRequest) -> int:
        return self.most

    async def stream(self, request: ModelRequest) -> AsyncIterator[TextDelta | ModelReply]:
        step = self.script[len(self.requests)]
        self.requests.append(request)
        if self.pause:
            await self.pause.wait()
        if isinstance(step, Exception):
            raise step
        for block in step.content:
            if block["type"] == "text":
                yield TextDelta(block["text"])
        yield step

    async def close(self) -> None:
        pass

    @property
    def last_result(self) -> Block:
        """What the model was told after its latest tool call."""
        result: Block = self.requests[-1].messages[-1]["content"][-1]
        return result


@dataclass
class Reply:
    events: list[tuple[str, dict[str, Any]]]

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.events]

    @property
    def text(self) -> str:
        return "".join(data["text"] for name, data in self.events if name == "text.delta")

    @property
    def error(self) -> str | None:
        return next((data["code"] for name, data in self.events if name == "error"), None)


def use_model(auth: Auth, *script: ModelReply | Exception, **options: Any) -> ScriptedModel:
    model = ScriptedModel(script, **options)
    auth.app.state.resources.model = model
    return model


async def new_chat(shop: Shop) -> str:
    response = await shop.http.post("conversations")
    assert response.status_code == 201, response.text
    identifier: str = response.json()["id"]
    return identifier


async def send(shop: Shop, chat: str, text: str = "Hello") -> Response:
    return await shop.http.post(f"conversations/{chat}/messages", json={"text": text})


async def ask(shop: Shop, chat: str, text: str = "Hello") -> Reply:
    response = await send(shop, chat, text)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for part in response.text.strip().split("\n\n"):
        name, data = part.split("\n")
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return Reply(events)


def failure(kind: Any, *, may_have_cost: bool = False) -> ModelError:
    return ModelError(kind, may_have_cost=may_have_cost)
