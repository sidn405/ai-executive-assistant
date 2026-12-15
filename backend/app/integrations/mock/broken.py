"""A model that is switched off, for the fault switch FAULT_CLAUDE_OFF. Every request fails at
once, as if the provider were down, so the paths that keep a call going without Claude can be
seen working."""

from collections.abc import AsyncIterator

from app.integrations.ports import ModelError, ModelReply, ModelRequest, TextDelta


class SwitchedOffModel:
    provider = "fault"

    def most_it_can_cost(self, request: ModelRequest) -> int:
        return 0

    async def stream(self, request: ModelRequest) -> AsyncIterator[TextDelta | ModelReply]:
        raise ModelError("unavailable", may_have_cost=False)
        yield  # pragma: no cover - makes this an async generator

    async def close(self) -> None:
        pass
