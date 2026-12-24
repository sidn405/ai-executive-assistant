"""One turn: a customer's message, any lookups, and the assistant's reply.

No transaction stays open while the model works. The question and reply are stored together at
the end, so a failed turn leaves the conversation as it was. Every tool so far only reads. The
first one that changes something will need its result stored even when the turn then fails.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import asdict, dataclass
from uuid import UUID

import structlog

from app.agents.instructions import Channel, Instructions
from app.auth.tenancy import OpensBusiness
from app.errors import AppError
from app.integrations.ports import (
    Block,
    Embedder,
    Failure,
    LanguageModel,
    ModelError,
    ModelReply,
    ModelRequest,
    TextDelta,
    ToolDefinition,
)
from app.services import assistant, conversations, plans, spending, toolbox
from app.services.card_payments import PayLinks
from app.utils.cards import hide_card_numbers

log = structlog.get_logger()

TURN_SECONDS = 120.0
MAX_MODEL_CALLS = 6

FAILURES: dict[Failure, str] = {
    "timeout": "The assistant took too long to answer. Try again.",
    "busy": "The assistant is busy right now. Try again in a minute.",
    "unavailable": "The assistant couldn't finish its answer. Try again.",
    "setup": "The assistant isn't working because of a setup problem on our side.",
}


@dataclass(frozen=True)
class Event:
    name: str
    data: dict[str, object]


Emit = Callable[[Event], None]


@dataclass(frozen=True)
class Turn:
    business: OpensBusiness
    model: LanguageModel
    limits: spending.Limits
    conversation_id: UUID
    instructions: Instructions
    tools: Sequence[ToolDefinition]
    history: Sequence[Block]
    question: str
    notes: Sequence[str] = ()  # our own remarks sent after the question, such as an interruption
    channel: Channel = "dashboard"
    embedder: Embedder | None = None  # for searching documents by meaning; words alone if None
    pay_links: PayLinks | None = None


async def prepare(
    business: OpensBusiness,
    model: LanguageModel,
    limits: spending.Limits,
    conversation_id: UUID,
    question: str,
    notes: Sequence[str] = (),
    channel: Channel = "dashboard",
    embedder: Embedder | None = None,
    pay_links: PayLinks | None = None,
) -> Turn:
    """Everything that can be refused before a reply starts."""
    question = hide_card_numbers(question)  # before it is stored or sent anywhere
    async with business.open("member") as access:
        if channel == "dashboard":
            await plans.check_chat(access)
        history = await conversations.claim(access, conversation_id, seconds=TURN_SECONDS + 30)
        return Turn(
            business,
            model,
            limits,
            conversation_id,
            await assistant.get_instructions(access, channel),
            await toolbox.offered(access, channel, pay_links),
            history,
            question,
            notes,
            channel,
            embedder,
            pay_links,
        )


def start(turn: Turn, running: set[asyncio.Task[None]]) -> AsyncIterator[Event]:
    """Run the turn on its own, so it is finished and stored even if the reader goes away."""
    queue: asyncio.Queue[Event | None] = asyncio.Queue()

    async def work() -> None:
        try:
            await run(turn, queue.put_nowait)
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(work())
    running.add(task)
    task.add_done_callback(running.discard)

    async def read() -> AsyncIterator[Event]:
        while (event := await queue.get()) is not None:
            yield event

    return read()


async def run(turn: Turn, emit: Emit) -> None:
    emit(Event("message.start", {}))
    try:
        async with asyncio.timeout(TURN_SECONDS):
            stop = await _converse(turn, emit)
    except AppError as error:
        log.info("turn_failed", code=error.code)
        problem = error
    except ModelError as error:
        log.warning("turn_failed", code=error.failure)
        problem = AppError(502, f"assistant_{error.failure}", FAILURES[error.failure])
    except TimeoutError:
        log.warning("turn_failed", code="timeout")
        problem = AppError(504, "assistant_timeout", FAILURES["timeout"])
    except asyncio.CancelledError:  # the server is stopping
        await release(turn)
        raise
    except Exception as error:
        log.error("turn_failed", code="internal", error_type=type(error).__name__)
        problem = AppError(500, "internal_error", "Something went wrong on our side.")
    else:
        emit(Event("message.end", {"cut_short": stop == "cut_short"}))
        return
    await release(turn)
    emit(Event("error", {"code": problem.code, "detail": problem.detail}))


async def _converse(turn: Turn, emit: Emit) -> str:
    question = [{"type": "text", "text": text} for text in (turn.question, *turn.notes)]
    said: list[Block] = [{"role": "user", "content": question}]
    for _ in range(MAX_MODEL_CALLS):
        reply, has_text = await _call_model(turn, said, emit)
        uses = [block for block in reply.content if block["type"] == "tool_use"]
        if reply.stop == "refusal":
            # Whatever was written before it is withdrawn, and any tool call may be incomplete.
            raise AppError(
                422,
                "assistant_declined",
                "The assistant can't help with that request. Try asking it another way.",
            )
        said.append({"role": "assistant", "content": reply.content})
        if reply.stop == "tool_use" and uses:
            if has_text:  # a remark such as "Let me check", not part of the answer
                emit(Event("text.withdrawn", {}))
            said.append({"role": "user", "content": [await _use(turn, use, emit) for use in uses]})
            continue
        if uses or not has_text:  # cut off in the middle of a tool call, or nothing to show
            raise ModelError("unavailable", may_have_cost=True)
        async with turn.business.open("member") as access:
            await conversations.finish(access, turn.conversation_id, said, reply.stop)
        log.info("turn_finished", stop=reply.stop, messages=len(said))
        return reply.stop
    log.warning("turn_too_many_steps")
    raise ModelError("unavailable", may_have_cost=True)


async def _call_model(turn: Turn, said: Sequence[Block], emit: Emit) -> tuple[ModelReply, bool]:
    request = ModelRequest(
        turn.instructions.platform,
        turn.instructions.business,
        turn.tools,
        [*turn.history, *said],
    )
    most = turn.model.most_it_can_cost(request)
    async with turn.business.open("member") as access:
        hold = await spending.reserve(access, most, turn.limits)

    async def settle(reply: ModelReply | None) -> None:
        async with turn.business.open("member") as access:
            await spending.settle(
                access,
                hold,
                reply.charges if reply else [],
                provider=turn.model.provider,
                source=turn.conversation_id,
            )

    reply: ModelReply | None = None
    has_text = False
    try:
        async for event in turn.model.stream(request):
            if isinstance(event, ModelReply):
                reply = event
            elif isinstance(event, TextDelta) and event.text:
                has_text = True
                emit(Event("text.delta", {"text": event.text}))
    except ModelError as error:
        if not error.may_have_cost:
            await settle(None)
        raise  # otherwise the held amount stays counted, because the real cost is unknown
    if reply is None:
        raise ModelError("unavailable", may_have_cost=True)
    await settle(reply)
    return reply, has_text


async def _use(turn: Turn, use: Block, emit: Emit) -> Block:
    label = conversations.lookup_label(use["name"])
    emit(Event("tool.started", {"label": label}))
    async with turn.business.open("member") as access:
        outcome = await toolbox.run(
            access,
            use["name"],
            use["input"],
            turn.channel,
            turn.conversation_id,
            turn.embedder,
            turn.pay_links,
        )
    emit(Event("tool.finished", {"label": label}))
    if outcome.action:
        emit(Event("call.action", {"kind": outcome.action.kind, "reason": outcome.action.reason}))
    if outcome.change:
        emit(Event("change.proposed", asdict(outcome.change)))
    return {
        "type": "tool_result",
        "tool_use_id": use["id"],
        "content": outcome.content,
        "is_error": outcome.is_error,
    }


async def release(turn: Turn) -> None:
    """Frees the conversation for another reply. Doing it twice is harmless."""
    try:
        async with turn.business.open("member") as access:
            await conversations.release(access, turn.conversation_id)
    except Exception as error:  # it frees itself when `busy_until` passes
        log.warning("release_failed", error_type=type(error).__name__)
