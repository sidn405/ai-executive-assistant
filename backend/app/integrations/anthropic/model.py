"""Claude through the Messages API."""

import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, cast

import anthropic
import structlog
from anthropic.types.beta import BetaMessage

from app.integrations.ports import (
    Block,
    Charge,
    Failure,
    ModelError,
    ModelReply,
    ModelRequest,
    Stop,
    TextDelta,
)

log = structlog.get_logger()

# Room for the model's thinking, which counts towards the limit, as well as a short reply.
MAX_TOKENS = 6000
BETAS = ["server-side-fallback-2026-07-01", "thinking-binding-controls-2026-08-01"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens, which is also millionths of a dollar per token."""

    input: Decimal
    output: Decimal
    cache_read: Decimal

    @property
    def cache_write(self) -> Decimal:
        return self.input * Decimal("1.25")


PRICES = {
    "claude-opus-5-5": Price(Decimal(4), Decimal(20), Decimal("0.20")),
    # Models that a declined request may be passed to.
    "claude-opus-5": Price(Decimal(5), Decimal(25), Decimal("0.50")),
    "claude-opus-4-8": Price(Decimal(5), Decimal(25), Decimal("0.50")),
}
# For a model missing above: high on purpose, so the spending limit errs on the safe side.
UNKNOWN_PRICE = Price(Decimal(10), Decimal(50), Decimal(1))

STOPS: dict[str | None, Stop] = {
    "end_turn": "end",
    "stop_sequence": "end",
    "tool_use": "tool_use",
    "max_tokens": "cut_short",
    "model_context_window_exceeded": "cut_short",
    "refusal": "refusal",
}


class ClaudeModel:
    provider = "anthropic"

    def __init__(self, client: anthropic.AsyncAnthropic, *, model: str, effort: Effort) -> None:
        if model not in PRICES:
            raise ValueError(f"LLM_MODEL_CHAT={model} has no price in {__name__}")
        self._client, self._model, self._effort = client, model, effort

    @classmethod
    def connect(cls, api_key: str | None, *, model: str, effort: Effort) -> "ClaudeModel":
        """Without a key, the SDK looks for one, or for a developer's own sign-in."""
        timeout = anthropic.Timeout(60, connect=5)
        client = anthropic.AsyncAnthropic(api_key=api_key, timeout=timeout)
        return cls(client, model=model, effort=effort)

    def most_it_can_cost(self, request: ModelRequest) -> int:
        price = PRICES[self._model]
        sent = json.dumps(self._body(request), ensure_ascii=False).encode()
        # Two bytes to a token overstates any ordinary text.
        most = len(sent) // 2 * price.cache_write + MAX_TOKENS * price.output
        return int(most) + 1

    async def stream(self, request: ModelRequest) -> AsyncIterator[TextDelta | ModelReply]:
        started = False
        try:
            async with self._client.beta.messages.stream(**self._body(request)) as stream:
                started = True
                async for event in stream:
                    if event.type == "text":
                        yield TextDelta(event.text)
                message = await stream.get_final_message()
        except anthropic.APIStatusError as error:
            log.warning("model_error", status=error.status_code, kind=error.type)
            failure = interrupted(error) if started else failure_for(error.status_code)
            raise ModelError(failure, may_have_cost=started) from error
        except anthropic.APITimeoutError as error:
            raise ModelError("timeout", may_have_cost=True) from error
        except (anthropic.APIError, ValueError) as error:
            # ValueError: a tool call that was not valid JSON.
            log.warning("model_error", error_type=type(error).__name__)
            raise ModelError("unavailable", may_have_cost=True) from error

        stop = STOPS.get(message.stop_reason)
        if stop is None:
            log.error("model_stop_unknown", stop_reason=message.stop_reason)
            raise ModelError("unavailable", may_have_cost=True)
        if message.input_transformations:
            # Expected when the owner changes settings during a conversation.
            log.info("model_thinking_dropped", blocks=len(message.input_transformations))
        yield ModelReply(replayable(message), stop, list(charges(message)))

    async def close(self) -> None:
        await self._client.close()

    def _body(self, request: ModelRequest) -> dict[str, Any]:
        cached = {"type": "ephemeral"}
        return {
            "model": self._model,
            "max_tokens": MAX_TOKENS,
            "betas": BETAS,
            # If a safety check declines a request, another model may still answer it.
            "fallbacks": "default",
            "output_config": {"effort": self._effort},
            # Thinking is tied to the instructions it was written under. When the owner edits
            # those during a conversation, drop the old thinking instead of failing.
            "thinking": {
                "type": "adaptive",
                "block_binding": {"prefix_mismatch_behavior": "drop_block"},
            },
            "cache_control": cached,
            "system": [
                {"type": "text", "text": text, "cache_control": cached}
                for text in (request.platform_rules, request.business_settings)
                if text  # an empty one is refused
            ],
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                    "eager_input_streaming": True,  # so the caller must validate the input
                }
                for tool in request.tools
            ],
            "messages": list(request.messages),
        }


def failure_for(status: int) -> Failure:
    if status in (408, 504):
        return "timeout"
    if status in (429, 529):
        return "busy"
    return "unavailable" if status >= 500 else "setup"


def interrupted(error: anthropic.APIStatusError) -> Failure:
    """A reply that fails after it started has HTTP status 200, so only the type is useful."""
    if error.type in ("overloaded_error", "rate_limit_error"):
        return "busy"
    return "timeout" if error.type == "timeout_error" else "unavailable"


def replayable(message: BetaMessage) -> list[Block]:
    """The reply's blocks in the form the API accepts back on the next request."""
    blocks = [cast(Block, block.to_dict(mode="json")) for block in message.content]
    switches = [i for i, block in enumerate(blocks) if block["type"] == "fallback"]
    last_switch = switches[-1] if switches else 0
    kept = []
    for i, block in enumerate(blocks):
        if i < last_switch and block["type"] in ("thinking", "redacted_thinking", "tool_use"):
            continue  # belongs to the model that declined
        if block["type"] == "text" and not block["text"].strip():
            continue  # refused as input
        block.pop("parsed_output", None)  # added by the SDK
        kept.append(block)
    return kept


def charges(message: BetaMessage) -> Iterator[Charge]:
    # One entry per attempt when a declined request was passed on. Otherwise just the total.
    attempts: list[Any] = [
        entry
        for entry in message.usage.iterations or []
        if entry.type in ("message", "fallback_message")
    ]
    for usage in attempts or [message.usage]:
        model = getattr(usage, "model", None) or message.model
        price = PRICES.get(model, UNKNOWN_PRICE)
        for metric, quantity, unit in (
            ("input_tokens", usage.input_tokens, price.input),
            ("output_tokens", usage.output_tokens, price.output),
            ("cache_read_tokens", usage.cache_read_input_tokens, price.cache_read),
            ("cache_write_tokens", usage.cache_creation_input_tokens, price.cache_write),
        ):
            if quantity:
                yield Charge(model, metric, quantity, unit)
