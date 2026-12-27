"""After a call: its summary, any approval requests, and one email to the owner.

Both jobs run in the background worker, at least once each, so both must be safe to repeat. A
summary is written once (unique per call), and the email is sent once (marked on the call, with
an idempotency key for the provider in case the mark is lost).
"""

import json
from collections.abc import Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.agents.summaries import DESCRIPTION, SUMMARY_RULES, TOOL, WE_CALLED, Summary
from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import (
    Block,
    LanguageModel,
    ModelError,
    ModelReply,
    ModelRequest,
    ToolDefinition,
    TransactionalMailer,
)
from app.models import (
    Appointment,
    ApprovalRequest,
    Assistant,
    BillingDocument,
    BusinessProfile,
    Call,
    CallSummary,
    Customer,
    Membership,
    Message,
    User,
)
from app.services import leads, spending, tasks
from app.services.automation_events import happened
from app.services.calls import CallerLine
from app.services.document_pdf import money
from app.services.outbox import CALL_EMAIL, enqueue_for_call
from app.services.relay import NOTE

log = structlog.get_logger()

# After this many failed attempts, the owner gets the call without a summary rather than late.
GIVE_UP_AFTER = 3
TOOLS = [ToolDefinition(TOOL, DESCRIPTION, Summary.model_json_schema())]


async def summarise(
    database: Database,
    model: LanguageModel,
    limits: spending.Limits,
    tenant_id: UUID,
    call_id: UUID,
    attempt: int,
) -> None:
    line = CallerLine(database, tenant_id)
    async with line.open("member") as access:
        call = await access.session.get(Call, call_id)
        if call is None or await access.session.scalar(
            select(CallSummary.id).where(CallSummary.call_id == call_id)
        ):
            return  # already done
        transcript = await _transcript(access, call)
        questions = await access.session.scalar(select(Assistant.intake_questions)) or []

    if not transcript:
        summary, source = (
            _fixed(
                "The caller hung up before saying anything."
                if call.direction == "inbound"
                else "They hung up before saying anything."
            ),
            "silent",
        )
    else:
        try:
            made = call.direction == "outbound"
            summary = await _ask(line, model, limits, call_id, transcript, questions, made=made)
            source = "claude" if model.provider == "anthropic" else "mock"
        except (ModelError, AppError, ValidationError) as error:
            final = attempt >= GIVE_UP_AFTER or isinstance(error, AppError)
            log.warning("call_summary_failed", error_type=type(error).__name__, final=final)
            if not final:
                raise
            summary = _fixed("This call could not be summarised. The transcript has the details.")
            source = "unavailable"
            if call.fallback:  # a message was taken without Claude: the owner needs its words
                summary = summary.model_copy(update={"message": callers_words(transcript)})
    await _save(line, call_id, summary, source)


async def _transcript(access: Access, call: Call) -> str:
    if call.conversation_id is None or call.transcript_erased_at is not None:
        return ""
    rows = await access.session.execute(
        select(Message.role, Message.content)
        .where(Message.conversation_id == call.conversation_id)
        .order_by(Message.sequence)
    )
    return render([(role, content) for role, content in rows.all()])


def callers_words(transcript: str) -> str:
    """What the caller said, as one text, when no summary could be written."""
    lines = transcript.splitlines()
    said = " / ".join(x.removeprefix("Caller: ") for x in lines if x.startswith("Caller: "))
    return said[:2000]  # the length a summary's message may have


def render(messages: Sequence[tuple[str, list[Block]]]) -> str:
    """Who said what. Lookups and thinking are left out; the summary needs only the words."""
    lines = []
    for role, content in messages:
        for block in content:
            text = block.get("text", "").strip() if block.get("type") == "text" else ""
            if not text:
                continue
            if role == "assistant":
                lines.append(f"Assistant: {text}")
            elif text.startswith(NOTE):
                lines.append(f"Phone system: {text.removeprefix(NOTE)}")
            else:
                lines.append(f"Caller: {text}")
    if not any(line.startswith("Caller: ") for line in lines):
        return ""
    return "\n".join(lines)


async def _ask(
    line: CallerLine,
    model: LanguageModel,
    limits: spending.Limits,
    call_id: UUID,
    transcript: str,
    questions: Sequence[str],
    *,
    made: bool = False,
) -> Summary:
    text = f"{WE_CALLED if made else ''}<transcript>\n{transcript}\n</transcript>"
    request = ModelRequest(
        SUMMARY_RULES,
        "<business_settings>\n"
        + json.dumps({"questions_to_ask_callers": list(questions)}, ensure_ascii=False)
        + "\n</business_settings>",
        TOOLS,
        [
            {
                "role": "user",
                "content": [{"type": "text", "text": text}],
            }
        ],
    )
    async with line.open("member") as access:
        hold = await spending.reserve(access, model.most_it_can_cost(request), limits)
    reply: ModelReply | None = None
    try:
        async for event in model.stream(request):
            if isinstance(event, ModelReply):
                reply = event
    finally:
        if reply is not None:
            async with line.open("member") as access:
                await spending.settle(
                    access, hold, reply.charges, provider=model.provider, source=call_id
                )
    if reply is None:
        raise ModelError("unavailable", may_have_cost=True)
    uses = [b for b in reply.content if b["type"] == "tool_use" and b["name"] == TOOL]
    if reply.stop == "refusal" or len(uses) != 1:
        raise ModelError("unavailable", may_have_cost=True)
    return Summary.model_validate(uses[0]["input"])


def _fixed(text: str) -> Summary:
    return Summary(
        caller_name=None,
        reason=None,
        summary=text,
        message=None,
        answers=[],
        owner_decisions=[],
        urgent=False,
    )


async def _save(line: CallerLine, call_id: UUID, summary: Summary, source: str) -> None:
    async with line.open("member") as access:
        session = access.session
        saved = await session.scalar(
            insert(CallSummary)
            .values(
                tenant_id=access.tenant_id,
                call_id=call_id,
                source=source,
                caller_name=summary.caller_name or None,
                reason=summary.reason,
                summary=summary.summary,
                message=summary.message,
                answers=[answer.model_dump() for answer in summary.answers],
                urgent=summary.urgent,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "call_id"])
            .returning(CallSummary.id)
        )
        if saved is None:
            return  # another attempt got there first
        call = await session.get(Call, call_id)
        assert call is not None  # noqa: S101 - the summary's foreign key needs it
        if call.screened_as_spam:
            # Kept for the record, so the owner can check the screening, but no email.
            log.info("call_summarised", source=source, spam=True)
            return
        # A time the assistant held is already waiting for the owner, as an appointment.
        held = await session.scalar(select(func.count()).where(Appointment.call_id == call_id))
        # So is a quote it drafted.
        quoted = await session.scalar(
            select(func.count()).where(
                BillingDocument.call_id == call_id, BillingDocument.kind == "quote"
            )
        )
        session.add_all(
            ApprovalRequest(
                tenant_id=access.tenant_id,
                call_id=call_id,
                customer_id=call.customer_id,
                kind=decision.kind,
                details=decision.details,
            )
            for decision in summary.owner_decisions
            if not (held and decision.kind == "booking")
            and not (quoted and decision.kind == "quote")
        )
        requests = [(d.kind, d.details) for d in summary.owner_decisions]
        # We called an existing customer: that is no new lead, and no caller left the message.
        they_called = call.direction == "inbound"
        if they_called:
            await leads.from_call(session, access.tenant_id, call, requests)
        await tasks.from_call(session, access.tenant_id, call, requests)
        if summary.message and they_called:
            await happened(session, access.tenant_id, "caller_message", call_id)
        if summary.caller_name and call.customer_id:
            # Only a name the customer did not have: one caller's words never replace another's.
            await session.execute(
                update(Customer)
                .where(Customer.id == call.customer_id, Customer.display_name.is_(None))
                .values(display_name=summary.caller_name)
            )
        await enqueue_for_call(session, access.tenant_id, CALL_EMAIL, call_id)
    log.info("call_summarised", source=source, approvals=len(summary.owner_decisions))


async def email_owner(
    database: Database, mailer: TransactionalMailer, origin: str, tenant_id: UUID, call_id: UUID
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        session = access.session
        # Locked while sending, so two workers cannot both send it.
        call = await session.scalar(select(Call).where(Call.id == call_id).with_for_update())
        if call is None or call.owner_notified_at is not None:
            return
        summary = await session.scalar(select(CallSummary).where(CallSummary.call_id == call_id))
        if summary is None:
            raise LookupError("no summary")  # retried; the summary job creates it first
        business, zone, email_silent = (
            await session.execute(
                select(
                    BusinessProfile.display_name,
                    BusinessProfile.timezone,
                    BusinessProfile.email_silent_calls,
                )
            )
        ).one()
        if summary.source == "silent" and not email_silent:
            # The owners chose not to hear about these; the call stays in call history.
            log.info("call_email_skipped", reason="silent")
            return
        held = (
            await session.execute(
                select(Appointment.starts_at, Appointment.title, Appointment.status)
                .where(Appointment.call_id == call_id)
                .order_by(Appointment.starts_at)
            )
        ).all()
        drafted = (
            await session.execute(
                select(
                    BillingDocument.id, BillingDocument.total_cents, BillingDocument.currency
                ).where(BillingDocument.call_id == call_id, BillingDocument.kind == "quote")
            )
        ).first()
        approvals = (
            await session.scalars(
                select(ApprovalRequest)
                .where(ApprovalRequest.call_id == call_id)
                .order_by(ApprovalRequest.created_at)
            )
        ).all()
        owners = (
            await session.execute(
                select(User.id, User.email)
                .join(Membership, Membership.user_id == User.id)
                .where(
                    Membership.role == "owner",
                    Membership.status == "active",
                    User.status == "active",
                )
            )
        ).all()
        times = [
            (f"{start.astimezone(ZoneInfo(zone)):%A %B %-d, %-I:%M %p}", title, status)
            for start, title, status in held
        ]
        quote = (drafted[0], money(drafted[1], drafted[2])) if drafted else None
        called = None
        if call.direction == "outbound":
            called = await session.scalar(
                select(Customer.display_name).where(Customer.id == call.customer_id)
            )
        subject, text = _email(
            business or "your business", call, summary, approvals, times, origin, quote, called
        )
        for user_id, email in owners:
            await mailer.send(
                to=email, subject=subject, text=text, idempotency_key=f"call-{call_id}-{user_id}"
            )
        call.owner_notified_at = func.now()
    log.info("call_email_sent", recipients=len(owners))


def _email(
    business: str,
    call: Call,
    summary: CallSummary,
    approvals: Sequence[ApprovalRequest],
    held: Sequence[tuple[str, str, str]],
    origin: str,
    quote: tuple[UUID, str] | None = None,
    customer: str | None = None,
) -> tuple[str, str]:
    who = (
        customer or summary.caller_name or call.from_number or "a caller who withheld their number"
    )
    who = " ".join(who.split())[:100]  # the caller's words: one line, never a header
    made = call.direction == "outbound"
    subject = f"{'URGENT: ' if summary.urgent else ''}Call {'to' if made else 'from'} {who}"
    lines = [
        f"The assistant at {business} called {who}, as approved."
        if made
        else f"{business} had a call from {who}."
    ]
    if call.from_number:
        lines.append(f"Number: {call.from_number}")
    if call.duration_seconds:  # 0 when the message was taken without the assistant
        lines.append(f"Length: {call.duration_seconds // 60} min {call.duration_seconds % 60} s")
    if call.fallback == "message_mode":
        lines.append(
            "Claude wasn't available during the call, so the assistant took a message without it "
            "and answered no questions."
        )
    elif call.fallback == "speech":
        why = (
            "The live connection failed"
            if call.status == "failed"
            else "Live answering was off for your plan"
        )
        lines.append(
            f"{why}, so the phone system took a message by speech recognition. It may contain "
            "mistakes."
        )
    elif call.status == "failed":
        lines.append("The call ended early because of a technical problem.")
    if call.transfer_status == "answered":
        lines.append("The assistant put the caller through to you, and you answered.")
    elif call.transfer_status in ("requested", "unanswered"):
        lines.append("The assistant tried to put the caller through to you, but nobody answered.")
    lines += ["", summary.summary]
    if summary.message:
        lines += ["", "Message for you:", summary.message]
    if summary.answers:
        lines += ["", "Answers to your questions:"]
        lines += [f"- {a['question']} {a['answer']}" for a in summary.answers]
    if approvals:
        lines += ["", "Waiting for your decision (the assistant promised nothing):"]
        lines += [f"- {a.kind.replace('_', ' ').capitalize()}: {a.details}" for a in approvals]
        lines.append(
            "Contact the caller yourself to confirm, then record your decision under Messages: "
            f"{origin}/messages"
        )
    if held:
        lines += ["", "Times the assistant held for you to approve (not confirmed to the caller):"]
        lines += [
            f"- {title}, {when}" + ("" if status == "pending" else f" ({status})")
            for when, title, status in held
        ]
        lines.append(f"Approve or decline them in your calendar: {origin}/calendar")
    if quote:
        lines += [
            "",
            f"The assistant drafted a quote for the caller from your stored prices ({quote[1]}). "
            "Nothing was sent. Check it, then issue and send it:",
            f"{origin}/quotes/{quote[0]}",
        ]
    if summary.source == "mock":
        lines += ["", "[MOCK] This summary was made by the practice model, not Claude."]
    lines += ["", f"Your dashboard: {origin}/"]
    return subject, "\n".join(lines)
