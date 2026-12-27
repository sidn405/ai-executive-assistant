"""One live call: what the caller says goes to the assistant, and its reply goes back as speech.

The reply is spoken while it is written. When the caller talks over it, the rest is dropped, and
the next question carries a note of what they actually heard, so the assistant does not assume
they heard it all. Conversation state lives in Redis for the length of the call, so a dropped
connection can carry on where it left off.
"""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

import structlog
from redis.asyncio import Redis

from app.agents.instructions import Channel
from app.auth.tenancy import OpensBusiness, SelectedBusiness
from app.database import Database
from app.errors import AppError
from app.integrations.ports import CallProvider, Embedder, LanguageModel, Started
from app.services import call_consents, calls, owner_line, owner_tools, spending, turns
from app.services.card_payments import PayLinks

log = structlog.get_logger()

STATE_SECONDS = 4 * 60 * 60
NOTE = "[Note from the phone system, not from the caller] "
# If Claude has written nothing after HOLD_SECONDS, the caller hears that it is coming. After
# GIVE_UP_SECONDS, or if Claude fails, the rest of the call is a scripted message-taker.
HOLD_SECONDS = 4.0
GIVE_UP_SECONDS = 12.0
HOLD = {"en": "One moment, please.", "es": "Un momento, por favor."}
TAKE_MESSAGE = {
    "en": "Sorry, I can't answer questions right now. I can take a message for the owner. "
    "Please tell me your name, your phone number, and what you'd like to pass on.",
    "es": "Lo siento, ahora no puedo responder preguntas. Puedo tomar un mensaje para el dueño. "
    "Dígame su nombre, su número de teléfono y lo que quiere que le transmita.",
}
ANYTHING_ELSE = {
    "en": "Thank you. Is there anything else you'd like to add?",
    "es": "Gracias. ¿Quiere añadir algo más?",
}
GOODBYE = {
    "en": "Thank you. I'll pass that on to the owner. Goodbye.",
    "es": "Gracias. Se lo transmitiré al dueño. Adiós.",
}
SORRY = {
    "en": "Sorry, I couldn't get that answer just now. Could you say that again?",
    "es": "Lo siento, no pude obtener esa respuesta. ¿Podría repetirlo?",
}

STOPPED = {
    "en": "You won't get any more calls from us. Goodbye.",
    "es": "No recibirá más llamadas nuestras. Adiós.",
}

# Without Claude, plain words are enough to stop calls we made.
WANTS_NONE = re.compile(
    r"\b(stop|quit|don'?t|do not|never|no more)\b.{0,20}\bcall|take me off|remove me"
    r"|no me llame|dejen? de llamar|no m[aá]s llamadas",
    re.I,
)

Speak = Callable[[str, bool], Awaitable[None]]  # text, and whether the reply is finished
HandOver = Callable[[str], Awaitable[None]]  # ends the live conversation, passing this on
UNANSWERED = (
    f"{NOTE}You tried to put the caller through to the owner, but nobody answered. The caller "
    "has just been told so and offered to leave a message. Take the message."
)


@dataclass
class State:
    conversation_id: str
    note: str | None = None
    replied: bool = False  # whether any reply has been stored, as against only the greeting
    taking_message: bool = False  # Claude failed: the script takes a message instead
    message_parts: int = 0
    # On the owner's line: a change that waits for their key press, and what came of earlier
    # ones, for the assistant to hear about with the owner's next words.
    pending: dict[str, Any] | None = None
    outcomes: list[str] = field(default_factory=list)


class LiveCall:
    def __init__(
        self,
        *,
        database: Database,
        redis: Redis,
        model: LanguageModel,
        limits: spending.Limits,
        provider: CallProvider,
        speak: Speak,
        hand_over: HandOver,
        embedder: Embedder | None = None,
        pay_links: PayLinks | None = None,
    ) -> None:
        self._database, self._redis, self._model = database, redis, model
        self._limits, self._provider, self._speak = limits, provider, speak
        self._hand_over = hand_over
        self._embedder, self._pay_links = embedder, pay_links
        self._call_sid = ""
        self._business: calls.Business | None = None
        self._line: OpensBusiness | None = None
        self._owner = False  # the owner, after their PIN
        self._channel: Channel = "phone"
        self._customer: str | None = None  # on a call we made: the number that was rung
        self._key = ""
        self._state = State("")
        self._reply: asyncio.Task[None] | None = None
        self._turn: turns.Turn | None = None  # the one being answered
        self._asked: str | None = None  # the question being answered, until its reply is stored

    @property
    def started(self) -> bool:
        return self._line is not None

    async def start(self, event: Started) -> bool:
        """False if the call must not go on: another account, or no business for the number."""
        if not self._provider.is_ours(event.account_sid):
            log.warning("call_refused", reason="account")
            return False
        business = await calls.find(self._database, event.dialled)
        if business is None:
            log.info("call_refused", reason="number")
            return False
        self._business, self._line = business, calls.CallerLine(self._database, business.tenant_id)
        owner_id = await calls.owner_on_call(self._line, event.call_sid)
        if owner_id is not None:
            # Their membership is checked again each time the business is opened, and the audit
            # log names them, with the call.
            self._owner = True
            self._line = SelectedBusiness(
                self._database, business.tenant_id, owner_id, event.call_sid
            )
            self._channel = "owner"
        else:
            self._customer = await calls.number_we_rang(self._line, event.call_sid)
            if self._customer is not None:
                self._channel = "outbound"
        self._key = f"t:{business.tenant_id}:call:{event.session_id}"
        saved = await self._redis.get(self._key)
        self._call_sid = event.call_sid
        if saved:
            self._state = State(**json.loads(saved))
        else:
            # A new conversation on a call that already had one: back from a transfer.
            earlier, transfer, fallback = await calls.resumed(self._line, event.call_sid)
            if earlier:
                note = UNANSWERED if transfer == "unanswered" else None
                self._state = State(str(earlier), note, replied=True)
                self._state.taking_message = fallback == "message_mode"
            else:
                self._state = State(str(await calls.start_conversation(self._line)))
            await self._save()
        conversation_id = UUID(self._state.conversation_id)
        await calls.call_connected(
            self._line, call_id=event.call_sid, conversation_id=conversation_id
        )
        log.info(
            "call_connected",
            tenant_id=business.tenant_id,
            reconnected=event.reconnected,
            resumed=bool(saved),
        )
        return True

    async def said(self, text: str) -> None:
        """The caller finished saying something."""
        if not text.strip():
            return
        if self._state.taking_message:
            if self._customer is not None and WANTS_NONE.search(text):
                await self._stop_calls(self._customer, f"They said: {text}")
                return
            await self._take(text)
            return
        received = asyncio.get_running_loop().time()
        unanswered = await self._stop_reply()
        waiting = self._state.pending
        notes = [n for n in (self._state.note, self._unheard(unanswered)) if n]
        notes += self._state.outcomes
        if waiting:
            notes.append(f"{NOTE}Still waiting for the owner to press 1: {waiting['spoken']}")
        if self._line is None:
            raise RuntimeError("said() before start()")
        try:
            turn = await turns.prepare(
                self._line,
                self._model,
                self._limits,
                UUID(self._state.conversation_id),
                text,
                notes,
                self._channel,
                self._embedder,
                self._pay_links,
            )
        except AppError as error:
            log.warning("call_turn_refused", code=error.code)
            _timing(received, "fallback", lookups=0)
            await self._fall_back(text)
            return
        self._state.note, self._state.outcomes = None, []
        await self._save()
        self._asked, self._turn = text, turn
        self._reply = asyncio.create_task(self._answer(turn, received))
        self._reply.add_done_callback(_report)

    async def pressed(self, digit: str) -> None:
        """A key on the owner's line: 1 makes the change that was read out, 2 drops it. This is
        the only way a change is made, so the assistant can't make one by itself. On a call we
        made, 9 stops them all, whatever the assistant is doing."""
        if self._customer is not None and digit == "9":
            await self._stop_calls(self._customer, "They pressed 9 to stop calls.")
            return
        if not self._owner or digit not in ("1", "2"):
            return
        assert self._line is not None  # noqa: S101 - set by start()
        if unheard := self._unheard(await self._stop_reply()):
            self._state.outcomes.append(unheard)
        pending, self._state.pending = self._state.pending, None
        if pending is None:
            await self._save()
            await self._speak(owner_tools.NOTHING[self._language], True)
            return
        await self._save()  # first, so a second press can't make the change again
        change = owner_tools.Change(**pending)
        if digit == "2":
            said = owner_tools.DROPPED[self._language]
        else:
            try:
                async with self._line.open("owner") as access:
                    said = await owner_tools.apply(access, change, self._language)
            except AppError as error:
                log.warning("owner_change_refused", code=error.code)
                await self._fall_back(None)
                return
            log.info("owner_change", kind=change.kind)
        self._state.outcomes.append(
            f'{NOTE}It read out: "{change.spoken}" The owner pressed {digit}. It told them: '
            f'"{said}"'
        )
        await self._save()
        await self._speak(said, True)

    async def _stop_calls(self, number: str, why: str) -> None:
        assert self._line is not None  # noqa: S101 - set by start()
        await self._stop_reply()
        said = STOPPED[self._language]
        async with self._line.open("member") as access:
            await call_consents.customer_stops(access, number)
            await calls.add_words(
                access,
                UUID(self._state.conversation_id),
                [("user", NOTE + why), ("assistant", said)],
            )
        await self._speak(said, True)
        await self._hand_over(json.dumps({"kind": "end", "reason": "finished"}))

    async def interrupted(self, heard: str) -> None:
        """The caller talked over the reply. Only `heard` reached them."""
        unanswered = await self._stop_reply()
        if unanswered is not None:
            note = (
                f'Before this, the caller said: "{unanswered}". You began to reply but were '
                f'interrupted. They heard only: "{heard}".'
            )
        elif self._state.replied:
            note = f'The caller interrupted your last reply. They heard only: "{heard}".'
        else:
            note = f'The caller interrupted the greeting. They heard only: "{heard}".'
        self._state.note = f"{NOTE}{note} Do not assume they heard the rest."
        await self._save()

    async def close(self) -> None:
        """The connection ended. State is kept, in case the provider reconnects."""
        await self._stop_reply()

    @property
    def _language(self) -> str:
        return (self._business.language if self._business else "en-US").split("-")[0]

    def _unheard(self, question: str | None) -> str | None:
        if question is None:
            return None
        return (
            f'{NOTE}Before this, the caller said: "{question}". '
            "Your reply to it did not reach them."
        )

    async def _answer(self, turn: turns.Turn, received: float) -> None:
        queue: asyncio.Queue[turns.Event | None] = asyncio.Queue()

        async def work() -> None:
            try:
                await turns.run(turn, queue.put_nowait)
            finally:
                queue.put_nowait(None)

        runner = asyncio.create_task(work())
        action: dict[str, object] | None = None
        proposed: dict[str, Any] | None = None
        # Written but not yet spoken. Speech can't be taken back, and what comes before a lookup
        # may be the assistant's notes to itself, so nothing is spoken until it proves to be the
        # answer.
        written: list[str] = []
        loop = asyncio.get_running_loop()
        began, held, spoken, lookups = loop.time(), False, False, 0
        try:
            while True:
                wait = None if spoken else (GIVE_UP_SECONDS if held else HOLD_SECONDS)
                try:
                    async with asyncio.timeout(
                        None if wait is None else max(0.0, began + wait - loop.time())
                    ):
                        event = await queue.get()
                except TimeoutError:
                    if not held:
                        held = True
                        _timing(received, "hold", lookups=lookups)
                        await self._speak(HOLD[self._language], True)
                        continue
                    log.warning("call_reply_too_slow")
                    _timing(received, "fallback", lookups=lookups, after_hold=True)
                    runner.cancel()
                    await asyncio.wait([runner])
                    await self._fall_back(self._asked)
                    return
                if event is None:
                    break
                if event.name == "call.action":
                    action = event.data
                    assert self._line is not None  # noqa: S101 - set by start()
                    kind, reason = str(action["kind"]), action.get("reason")
                    await calls.handed_over(
                        self._line, self._call_sid, kind, str(reason) if reason else None
                    )
                elif event.name == "change.proposed":
                    proposed = dict(event.data)
                elif event.name == "tool.started":
                    lookups += 1
                elif event.name == "text.delta":
                    written.append(str(event.data["text"]))
                elif event.name == "text.withdrawn":
                    written.clear()
                elif event.name == "message.end":
                    self._asked = None
                    spoken = True
                    _timing(received, "reply", lookups=lookups, after_hold=held)
                    await self._speak("".join(written), False)
                    if not self._state.replied:
                        self._state.replied = True
                        await self._save()
                    await self._speak("", True)
                    if proposed:
                        # In the phone system's words, from the records: what the owner confirms
                        # is what they were read, whatever the assistant said about it.
                        self._state.pending = proposed
                        await self._save()
                        await self._speak(str(proposed["spoken"]), True)
                    if action:  # after the last words, so the caller hears them first
                        log.info("call_handed_over", kind=action["kind"])
                        await self._hand_over(json.dumps(action))
                elif event.name == "error" and event.data.get("code") == "assistant_declined":
                    self._asked = None
                    _timing(received, "sorry", lookups=lookups, after_hold=held)
                    await self._speak(SORRY[self._language], True)
                elif event.name == "error":  # Claude is down, busy or over its limit
                    _timing(received, "fallback", lookups=lookups, after_hold=held)
                    await self._fall_back(self._asked)
        finally:
            if not runner.done():
                runner.cancel()
            await asyncio.wait([runner])  # lets the turn free the conversation

    async def _fall_back(self, question: str | None) -> None:
        """From now on, the call takes a message without Claude."""
        self._asked = None
        if self._line is None:
            return
        log.warning("call_fell_back", reason="claude")
        if self._owner:  # no message to take: they would be leaving it for themselves
            await self._speak(owner_line.TROUBLE[self._language], True)
            await self._hand_over(json.dumps({"kind": "end", "reason": "trouble"}))
            return
        prompt = TAKE_MESSAGE[self._language]
        said = [("user", question)] if question else []
        await calls.fell_back(
            self._line,
            self._call_sid,
            UUID(self._state.conversation_id),
            [*said, ("assistant", prompt)],
        )
        self._state.taking_message = True
        await self._save()
        await self._speak(prompt, True)

    async def _take(self, text: str) -> None:
        assert self._line is not None  # noqa: S101 - set by start()
        self._state.message_parts += 1
        done = self._state.message_parts >= 2
        reply = (GOODBYE if done else ANYTHING_ELSE)[self._language]
        await calls.message_words(
            self._line,
            UUID(self._state.conversation_id),
            [("user", text), ("assistant", reply)],
        )
        await self._save()
        await self._speak(reply, True)
        if done:
            await self._hand_over(json.dumps({"kind": "end", "reason": "message_taken"}))

    async def _stop_reply(self) -> str | None:
        """Stops a reply in progress. Returns its question if the reply was never stored."""
        unanswered, self._asked = self._asked, None
        if self._reply and not self._reply.done():
            self._reply.cancel()
            await asyncio.wait([self._reply])
            # A reply cancelled before it began never ran the code that frees the conversation.
            if self._turn:
                await turns.release(self._turn)
        self._reply = self._turn = None
        return unanswered

    async def _save(self) -> None:
        await self._redis.set(self._key, json.dumps(asdict(self._state)), ex=STATE_SECONDS)


def _timing(received: float, kind: str, *, lookups: int, after_hold: bool = False) -> None:
    """How long the caller waited for words: from Twilio handing us what they said to our first
    words going back. Twilio's own time (noticing they stopped, and speaking our text) is not in
    it. No words, numbers or names: only the figures. `scripts/reply-timings.py` sums them up."""
    milliseconds = round((asyncio.get_running_loop().time() - received) * 1000)
    log.info(
        "call_reply_timing", kind=kind, ms=milliseconds, lookups=lookups, after_hold=after_hold
    )


def _report(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()):
        log.warning("call_reply_failed", error_type=type(error).__name__)
