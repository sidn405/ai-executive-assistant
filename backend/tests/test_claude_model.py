"""The Claude adapter against recorded-style responses. Nothing here calls the real API."""

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import anthropic
import httpx2
import pytest

from app.config import Settings
from app.dependencies import build_model
from app.integrations.anthropic.model import ClaudeModel
from app.integrations.ports import ModelError, ModelReply, ModelRequest, TextDelta, ToolDefinition

REQUEST = ModelRequest(
    "Rules",
    "Settings",
    [ToolDefinition("list_services", "Lists them", {"type": "object", "properties": {}})],
    [{"role": "user", "content": [{"type": "text", "text": "Hello"}]}],
)
USAGE = {
    "input_tokens": 100,
    "output_tokens": 1,
    "cache_read_input_tokens": 1000,
    "cache_creation_input_tokens": 400,
}
Handler = Callable[[httpx2.Request], httpx2.Response]


def claude(handler: Handler) -> ClaudeModel:
    client = anthropic.AsyncAnthropic(
        api_key="test",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return ClaudeModel(client, model="claude-opus-5-5", effort="low")


def stream(*blocks: dict[str, Any], stop: str = "end_turn", **usage: Any) -> Handler:
    events: list[dict[str, Any]] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": USAGE,
            },
        }
    ]
    for index, block in enumerate(blocks):
        start, deltas = dict(block), []
        if block["type"] == "text":
            start["text"] = ""
            deltas = [{"type": "text_delta", "text": word} for word in block["text"].split("|")]
        if block["type"] == "tool_use":
            start["input"] = {}
            deltas = [{"type": "input_json_delta", "partial_json": block["input"]}]
        if block["type"] == "thinking":
            start["signature"] = ""
            deltas = [{"type": "signature_delta", "signature": block["signature"]}]
        events.append({"type": "content_block_start", "index": index, "content_block": start})
        events += [{"type": "content_block_delta", "index": index, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": index})
    delta = {"stop_reason": stop, "stop_sequence": None}
    events.append(
        {"type": "message_delta", "delta": delta, "usage": USAGE | {"output_tokens": 50} | usage}
    )
    events.append({"type": "message_stop"})
    return lambda _: sse(*events)


def sse(*events: dict[str, Any]) -> httpx2.Response:
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=body)


async def run(model: ClaudeModel) -> tuple[list[str], ModelReply]:
    events = [event async for event in model.stream(REQUEST)]
    *deltas, reply = events
    assert isinstance(reply, ModelReply)
    return [d.text for d in deltas if isinstance(d, TextDelta)], reply


async def failure(handler: Handler) -> tuple[str, bool]:
    with pytest.raises(ModelError) as caught:
        await run(claude(handler))
    return caught.value.failure, caught.value.may_have_cost


async def test_text_is_streamed_and_costs_are_exact() -> None:
    texts, reply = await run(claude(stream({"type": "text", "text": "Hello| there"})))
    assert texts == ["Hello", " there"]
    assert reply.content == [{"type": "text", "text": "Hello there"}]
    assert reply.stop == "end"
    # $4 in, $20 out, $0.20 cache read and $5 cache write for each million tokens
    assert {c.metric: c.cost_micros for c in reply.charges} == {
        "input_tokens": 400,
        "output_tokens": 1000,
        "cache_read_tokens": 200,
        "cache_write_tokens": 2000,
    }


async def test_the_request_is_one_claude_opus_5_5_accepts() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return stream({"type": "text", "text": "Hi"})(request)

    await run(claude(handler))
    body = json.loads(seen[0].content)
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"] == {"effort": "low"}
    assert body["fallbacks"] == "default"
    assert body["thinking"]["block_binding"] == {"prefix_mismatch_behavior": "drop_block"}
    assert [part["text"] for part in body["system"]] == ["Rules", "Settings"]
    assert body["tools"][0]["eager_input_streaming"] is True
    assert body["messages"] == REQUEST.messages
    assert not {"temperature", "top_p", "top_k", "tool_choice"} & body.keys()
    betas = seen[0].headers["anthropic-beta"]
    assert "server-side-fallback-2026-07-01" in betas
    assert "thinking-binding-controls-2026-08-01" in betas
    assert str(body).count("cache_control") <= 4


async def test_empty_settings_are_left_out_because_claude_refuses_them() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return stream({"type": "text", "text": "Hi"})(request)

    async for _ in claude(handler).stream(replace(REQUEST, business_settings="")):
        pass
    assert [part["text"] for part in json.loads(seen[0].content)["system"]] == ["Rules"]


async def test_thinking_and_tool_calls_are_kept_for_the_next_request() -> None:
    _, reply = await run(
        claude(
            stream(
                {"type": "thinking", "thinking": "", "signature": "signed"},
                {"type": "tool_use", "id": "t1", "name": "find", "input": '{"query": "a"}'},
                stop="tool_use",
            )
        )
    )
    assert reply.stop == "tool_use"
    assert reply.content == [
        {"type": "thinking", "thinking": "", "signature": "signed"},
        {"type": "tool_use", "id": "t1", "name": "find", "input": {"query": "a"}},
    ]


async def test_a_declined_request_passed_to_another_model() -> None:
    def attempt(kind: str, model: str, output: int) -> dict[str, Any]:
        return USAGE | {"type": kind, "model": model, "output_tokens": output}

    switch = {
        "type": "fallback",
        "from": {"model": "claude-opus-5-5"},
        "to": {"model": "claude-opus-4-8"},
        "trigger": {"type": "refusal", "category": "cyber"},
    }
    _, reply = await run(
        claude(
            stream(
                {"type": "thinking", "thinking": "", "signature": "first model"},
                {"type": "text", "text": "Partly"},
                switch,
                {"type": "text", "text": " answered"},
                iterations=[
                    attempt("message", "claude-opus-5-5", 10),
                    attempt("fallback_message", "claude-opus-4-8", 10),
                ],
            )
        )
    )
    assert [block["type"] for block in reply.content] == ["text", "fallback", "text"]
    assert reply.content[1]["from"] == {"model": "claude-opus-5-5"}
    output = {c.model: c.cost_micros for c in reply.charges if c.metric == "output_tokens"}
    assert output == {"claude-opus-5-5": 200, "claude-opus-4-8": 250}


@pytest.mark.parametrize(
    ("reason", "stop"),
    [
        ("max_tokens", "cut_short"),
        ("refusal", "refusal"),
        ("model_context_window_exceeded", "cut_short"),
    ],
)
async def test_stop_reasons(reason: str, stop: str) -> None:
    _, reply = await run(claude(stream({"type": "text", "text": "Hm"}, stop=reason)))
    assert reply.stop == stop


async def test_an_unknown_stop_reason_is_a_failure() -> None:
    assert await failure(stream(stop="something_new")) == ("unavailable", True)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, "setup"),
        (401, "setup"),
        (429, "busy"),
        (500, "unavailable"),
        (504, "timeout"),
        (529, "busy"),
    ],
)
async def test_refused_requests_cost_nothing(status: int, expected: str) -> None:
    body = {"type": "error", "error": {"type": "x", "message": "private"}}
    assert await failure(lambda _: httpx2.Response(status, json=body)) == (expected, False)


@pytest.mark.parametrize(
    ("kind", "expected"), [("overloaded_error", "busy"), ("api_error", "unavailable")]
)
async def test_errors_after_the_reply_started_may_have_cost(kind: str, expected: str) -> None:
    error = {"type": "error", "error": {"type": kind, "message": "private"}}
    assert await failure(lambda _: sse(error)) == (expected, True)


@pytest.mark.parametrize(
    ("error", "expected"),
    [(httpx2.ReadTimeout("slow"), "timeout"), (httpx2.ConnectError("gone"), "unavailable")],
)
async def test_connection_problems(error: Exception, expected: str) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise error

    assert await failure(handler) == (expected, True)


async def test_a_broken_tool_call_is_a_failure() -> None:
    broken = {"type": "tool_use", "id": "t1", "name": "find", "input": '{"query": ]'}
    assert await failure(stream(broken, stop="tool_use")) == ("unavailable", True)


def test_the_held_amount_covers_the_most_a_reply_can_cost() -> None:
    most = claude(stream()).most_it_can_cost(REQUEST)
    assert 120_000 < most < 130_000  # 6,000 tokens of output at $20 for each million, and a little


def test_a_model_without_a_known_price_is_refused() -> None:
    settings = Settings(
        _env_file=None, llm_provider="anthropic", anthropic_api_key="x", llm_model_chat="other"
    )
    with pytest.raises(ValueError, match="has no price"):
        build_model(settings)
