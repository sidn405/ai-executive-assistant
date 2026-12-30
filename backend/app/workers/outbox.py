"""Carries out work saved in the outbox, at least once per event."""

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import text

from app import legal
from app.auth.service import delete_expired
from app.config import Settings
from app.database import Database
from app.dependencies import Resources
from app.integrations.calendars import CalendarProviders
from app.integrations.mock.mailer import DevOutboxMailer
from app.integrations.ports import (
    Attachment,
    BillingProvider,
    CallProvider,
    CardPayments,
    Embedder,
    LanguageModel,
    Mailer,
    TransactionalMailer,
)
from app.integrations.resend.mailer import ResendMailer
from app.integrations.zapier import Zapier
from app.services import (
    automations,
    briefing,
    calendar_sync,
    call_summaries,
    card_payments,
    customer_emails,
    document_emails,
    knowledge_documents,
    leaving,
    newsletters,
    numbers,
    outbound_calls,
    payments,
    people,
    quickbooks,
    supplies,
    tasks,
    zapier,
)
from app.services.account_email import send_account_email
from app.services.calls import erase_expired_transcripts
from app.services.outbox import (
    ACCOUNT_EMAIL,
    APPOINTMENT_REMINDER,
    AUTOMATION_DUE,
    AUTOMATION_RUN,
    BILLING_CHECK,
    BILLING_EMAIL,
    BILLING_SYNC,
    BRIEFING,
    BRIEFING_EMAIL,
    BUSINESS_NOTICE,
    CALENDAR_SYNC,
    CALL_EMAIL,
    CALL_SUMMARY,
    CUSTOMER_EMAIL,
    DOCUMENT_EMAIL,
    EMBED_DOCUMENT,
    ERASE_BUSINESS,
    EXTRA_MINUTES,
    INVITATION,
    NEWSLETTER_BATCH,
    NEWSLETTER_TEST,
    NUMBER_PURCHASE,
    OUTBOUND_CALL,
    PAYMENT_EMAIL,
    PAYMENT_SYNC,
    QUICKBOOKS_INVOICE,
    SUPPLIES_DUE,
    SUPPLY_ORDER,
    TASK_REMINDER,
    ZAPIER_EVENT,
    forget_finished,
    queue_automations,
    queue_billing_checks,
    queue_briefings,
    queue_calendar_syncs,
    queue_missing_embeddings,
    queue_supplies,
)
from app.services.quickbooks import QuickBooksAccess
from app.services.spending import Limits
from app.utils.alerts import where

log = structlog.get_logger()

# Jobs mostly wait: for Claude to write a summary, or for an email to be taken. Done one at a time,
# the summaries of 20 calls held up everything behind them for minutes (docs/LOAD_TEST.md).
AT_ONCE = 10
AT_ONCE_IN_API = 3  # they share its database connections with live calls
EVENT_TIMEOUT_SECONDS = 45
LEASE = timedelta(minutes=2)  # longer than a job can take: after it, another worker tries again
STOP_SECONDS = 8.0  # how long unfinished jobs get when the process is told to stop
MAX_ATTEMPTS = 8
POLL_SECONDS = 1.0
CLEANUP_SECONDS = 3600.0
# Calendars have no reliable way to tell the app of changes, so each is asked this often.
CALENDAR_SECONDS = 300.0
BRIEFING_SECONDS = 60.0  # and scheduled automations and supplies


@dataclass(frozen=True)
class Event:
    id: UUID
    tenant_id: UUID | None
    kind: str
    payload: dict[str, Any]
    attempts: int


def build_mailer(settings: Settings) -> Mailer:
    if settings.mail_provider == "resend":
        assert settings.resend_api_key and settings.mail_from  # noqa: S101 - checked by Settings
        return ResendMailer(
            api_key=settings.resend_api_key.get_secret_value(), sender=settings.mail_from
        )
    return DevOutboxMailer(settings.dev_outbox_dir)


class SignedMailer:
    """Says at the end of each email who runs the site."""

    def __init__(self, mailer: TransactionalMailer, signature: str) -> None:
        self._mailer, self._signature = mailer, signature

    async def send(
        self,
        *,
        to: str,
        subject: str,
        text: str,
        idempotency_key: str | None = None,
        sender_name: str | None = None,
        reply_to: str | None = None,
        attachments: Sequence[Attachment] = (),
    ) -> None:
        await self._mailer.send(
            to=to,
            subject=subject,
            text=text + self._signature,
            idempotency_key=idempotency_key,
            sender_name=sender_name,
            reply_to=reply_to,
            attachments=attachments,
        )


class OutboxWorker:
    def __init__(
        self,
        database: Database,
        mailer: Mailer,
        origin: str,
        model: Callable[[], LanguageModel],
        limits: Limits,
        embedder: Embedder | None = None,
        *,
        calendars: CalendarProviders | None = None,
        billing: BillingProvider | None = None,
        card_payments: CardPayments | None = None,
        quickbooks: QuickBooksAccess | None = None,
        zapier: Zapier | None = None,
        calls: CallProvider | None = None,
        buying: numbers.Buying | None = None,
        signature: str = "",
        at_once: int = AT_ONCE,
        stop_seconds: float = STOP_SECONDS,
    ) -> None:
        # For what the site itself writes. Not for what a business sends, or is told about its work.
        self._own_mailer = SignedMailer(mailer, signature)
        self._database, self._mailer, self._origin = database, mailer, origin
        self._model, self._limits = model, limits  # the model is looked up for each job
        self._embedder = embedder
        self._calendars = calendars
        self._billing = billing
        self._card_payments = card_payments
        self._quickbooks, self._zapier = quickbooks, zapier
        self._calls = calls  # None: this site calls no customers
        self._buying = buying  # phone numbers
        self._at_once, self._stop_seconds = at_once, stop_seconds

    async def run(self) -> None:
        """Run until cancelled. Jobs in progress are then given a moment to finish."""
        jobs: set[asyncio.Task[None]] = set()
        try:
            await self._keep_going(jobs)
        finally:
            if jobs:
                _, unfinished = await asyncio.wait(jobs, timeout=self._stop_seconds)
                for job in unfinished:  # done again once its lease runs out
                    job.cancel()
                await asyncio.gather(*unfinished, return_exceptions=True)

    async def _keep_going(self, jobs: set[asyncio.Task[None]]) -> None:
        next_cleanup = next_calendars = next_briefings = 0.0
        while True:
            try:
                if time.monotonic() >= next_cleanup:
                    await self.clean_up()
                    next_cleanup = time.monotonic() + CLEANUP_SECONDS
                if time.monotonic() >= next_calendars:
                    next_calendars = time.monotonic() + CALENDAR_SECONDS
                    await self.queue_calendar_syncs()
                if time.monotonic() >= next_briefings:
                    next_briefings = time.monotonic() + BRIEFING_SECONDS
                    await self.queue_briefings()
                    await self.queue_automations()
                    await self.queue_supplies()
                if len(jobs) < self._at_once:
                    for event in await self._claim(self._at_once - len(jobs)):
                        job = asyncio.create_task(self._carry_out(event))
                        jobs.add(job)
                        job.add_done_callback(jobs.discard)
            except Exception as error:
                log.error("worker_error", error_type=type(error).__name__, at=where(error))
            if len(jobs) == self._at_once:  # so that the next one waits for nothing but a place
                await asyncio.wait(jobs, timeout=POLL_SECONDS, return_when=asyncio.FIRST_COMPLETED)
            else:
                await asyncio.sleep(POLL_SECONDS)

    async def clean_up(self) -> None:
        """Hourly: expired sign-in data, what callers said once its time is up, businesses
        whose 30 days are over, a check of each plan's usage and payment, and old job records."""
        await delete_expired(self._database)
        await erase_expired_transcripts(self._database)
        await leaving.queue_erasures(self._database)
        async with self._database.system_session() as session:
            await queue_billing_checks(session)
        async with self._database.system_session() as session:
            forgotten = await forget_finished(session, datetime.now(UTC))
        if forgotten:
            log.info("finished_work_forgotten", records=forgotten)
        if self._embedder:  # documents uploaded while embeddings were off, or by another model
            async with self._database.system_session() as session:
                queued = await queue_missing_embeddings(session, self._embedder.model)
            if queued:
                log.info("embeddings_queued", documents=queued)

    async def queue_calendar_syncs(self) -> None:
        if self._calendars and self._calendars.sealer:
            async with self._database.system_session() as session:
                await queue_calendar_syncs(session)

    async def queue_briefings(self) -> None:
        async with self._database.system_session() as session:
            await queue_briefings(session, datetime.now(UTC))

    async def queue_automations(self) -> None:
        async with self._database.system_session() as session:
            await queue_automations(session, datetime.now(UTC))

    async def queue_supplies(self) -> None:
        async with self._database.system_session() as session:
            await queue_supplies(session, datetime.now(UTC))

    async def run_once(self) -> int:
        """The jobs that are due now, for tests and the checks on the real Claude."""
        events = await self._claim(self._at_once)
        await asyncio.gather(*(self._carry_out(event) for event in events))
        return len(events)

    async def _carry_out(self, event: Event) -> None:
        error = await self._attempt(event)
        try:
            await self._finish(event, error)
        except Exception as problem:  # done again once its lease runs out
            log.error("worker_error", error_type=type(problem).__name__, at=where(problem))

    async def _attempt(self, event: Event) -> str | None:
        try:
            async with asyncio.timeout(EVENT_TIMEOUT_SECONDS):
                await self._handle(event)
        except Exception as error:
            # The type only: provider messages can contain addresses.
            log.error(
                "outbox_attempt_failed",
                event_id=str(event.id),
                kind=event.kind,
                attempt=event.attempts,
                final=event.attempts >= MAX_ATTEMPTS,
                error_type=type(error).__name__,
                at=where(error),
            )
            return type(error).__name__
        return None

    async def _handle(self, event: Event) -> None:
        if event.kind == ACCOUNT_EMAIL:
            await send_account_email(self._database, self._own_mailer, self._origin, event.payload)
        elif event.kind == CALL_SUMMARY and event.tenant_id:
            await call_summaries.summarise(
                self._database,
                self._model(),
                self._limits,
                event.tenant_id,
                UUID(event.payload["call_id"]),
                event.attempts,
            )
        elif event.kind == CALL_EMAIL and event.tenant_id:
            await call_summaries.email_owner(
                self._database,
                self._mailer,
                self._origin,
                event.tenant_id,
                UUID(event.payload["call_id"]),
            )
        elif event.kind == TASK_REMINDER and event.tenant_id:
            await tasks.send_reminder(
                self._database,
                self._mailer,
                self._origin,
                event.tenant_id,
                UUID(event.payload["task_id"]),
                datetime.fromisoformat(event.payload["remind_at"]),
            )
        elif event.kind == BRIEFING and event.tenant_id:
            await briefing.queue_emails(
                self._database, event.tenant_id, date.fromisoformat(event.payload["day"])
            )
        elif event.kind == BRIEFING_EMAIL and event.tenant_id:
            await briefing.send(
                self._database,
                self._mailer,
                self._origin,
                event.tenant_id,
                UUID(event.payload["user_id"]),
                date.fromisoformat(event.payload["day"]),
            )
        elif event.kind == DOCUMENT_EMAIL and event.tenant_id:
            await document_emails.send(
                self._database,
                self._mailer,
                event.tenant_id,
                UUID(event.payload["send_id"]),
                self._pay_links(),
            )
        elif event.kind == CUSTOMER_EMAIL and event.tenant_id:
            await customer_emails.send(
                self._database, self._mailer, event.tenant_id, UUID(event.payload["message_id"])
            )
        elif event.kind == APPOINTMENT_REMINDER and event.tenant_id:
            await customer_emails.make_reminder(
                self._database,
                event.tenant_id,
                UUID(event.payload["appointment_id"]),
                datetime.fromisoformat(event.payload["starts_at"]),
            )
        elif event.kind == AUTOMATION_DUE and event.tenant_id:
            await automations.come_due(
                self._database,
                event.tenant_id,
                UUID(event.payload["automation_id"]),
                datetime.fromisoformat(event.payload["at"]),
            )
        elif event.kind == AUTOMATION_RUN and event.tenant_id:
            await automations.carry_out(
                self._database,
                event.tenant_id,
                UUID(event.payload["run_id"]),
                self._pay_links(),
                plans_on=self._billing is not None,
                last_try=event.attempts >= MAX_ATTEMPTS,
            )
        elif event.kind == SUPPLIES_DUE and event.tenant_id:
            await supplies.prepare_due(
                self._database, event.tenant_id, plans_on=self._billing is not None
            )
        elif event.kind == SUPPLY_ORDER and event.tenant_id:
            await supplies.send(
                self._database,
                self._mailer,
                event.tenant_id,
                UUID(event.payload["order_id"]),
                last_try=event.attempts >= MAX_ATTEMPTS,
            )
        elif event.kind == INVITATION and event.tenant_id:
            await people.send_invitation(
                self._database,
                self._own_mailer,
                self._origin,
                event.tenant_id,
                UUID(event.payload["invitation_id"]),
            )
        elif event.kind == BUSINESS_NOTICE and event.tenant_id:
            await leaving.send_notice(
                self._database,
                self._own_mailer,
                self._origin,
                event.tenant_id,
                event.id,
                event.payload,
            )
        elif event.kind == ERASE_BUSINESS and event.tenant_id:
            await leaving.erase(
                self._database,
                event.tenant_id,
                billing=self._billing,
                calendars=self._calendars,
                books=self._quickbooks,
                calls=self._buying.provider if self._buying else None,
            )
        elif event.kind == NEWSLETTER_BATCH and event.tenant_id:
            await newsletters.send_batch(
                self._database,
                self._mailer,
                self._origin,
                event.tenant_id,
                UUID(event.payload["newsletter_id"]),
                event.payload["batch"],
                last_try=event.attempts >= MAX_ATTEMPTS,
            )
        elif event.kind == NEWSLETTER_TEST and event.tenant_id:
            await newsletters.send_test(
                self._database,
                self._mailer,
                self._origin,
                event.tenant_id,
                UUID(event.payload["newsletter_id"]),
                UUID(event.payload["user_id"]),
                event.id,
            )
        elif event.kind == EMBED_DOCUMENT and event.tenant_id:
            if self._embedder is None:
                # Queued by a process that has embeddings on. Refused, not marked done, so a worker
                # that has them picks it up when it is tried again.
                raise LookupError("embeddings are off in this worker")
            await knowledge_documents.embed_document(
                self._database, self._embedder, event.tenant_id, UUID(event.payload["document_id"])
            )
        elif event.kind == CALENDAR_SYNC and event.tenant_id:
            if self._calendars is None:
                raise LookupError("calendar sync is not set up in this worker")
            await calendar_sync.sync(
                self._database,
                self._calendars,
                event.tenant_id,
                UUID(event.payload["connection_id"]),
            )
        elif event.kind == BILLING_CHECK and event.tenant_id:
            await payments.check(self._database, self._billing, event.tenant_id)
        elif event.kind == BILLING_EMAIL and event.tenant_id:
            await payments.send_email(
                self._database,
                self._own_mailer,
                self._origin,
                event.tenant_id,
                event.id,
                event.payload,
            )
        elif event.kind == PAYMENT_SYNC and event.tenant_id:
            if self._card_payments is None:
                raise LookupError("online payments are not set up in this worker")
            await card_payments.sync(
                self._database, self._card_payments, event.tenant_id, event.payload
            )
        elif event.kind == PAYMENT_EMAIL and event.tenant_id:
            await card_payments.send_email(
                self._database,
                self._mailer,
                self._origin,
                event.tenant_id,
                event.id,
                event.payload,
            )
        elif event.kind == QUICKBOOKS_INVOICE and event.tenant_id:
            if self._quickbooks is None:
                raise LookupError("QuickBooks is not set up in this worker")
            await quickbooks.send_invoice(
                self._database,
                self._quickbooks,
                event.tenant_id,
                UUID(event.payload["document_id"]),
                plans_on=self._billing is not None,
                last_try=event.attempts >= MAX_ATTEMPTS,
            )
        elif event.kind == ZAPIER_EVENT and event.tenant_id:
            if self._zapier is None:
                raise LookupError("Zapier is not set up in this worker")
            await zapier.tell(
                self._database,
                self._zapier,
                event.tenant_id,
                hook_id=UUID(event.payload["hook_id"]),
                event=event.payload["event"],
                subject_id=UUID(event.payload["subject_id"]),
                plans_on=self._billing is not None,
            )
        elif event.kind == NUMBER_PURCHASE and event.tenant_id:
            await numbers.carry_out(
                self._database,
                self._buying,
                self._origin,
                event.tenant_id,
                UUID(event.payload["number_id"]),
                last_try=event.attempts >= MAX_ATTEMPTS,
            )
        elif event.kind == OUTBOUND_CALL and event.tenant_id:
            await outbound_calls.dial(
                self._database,
                self._calls,
                self._origin,
                event.tenant_id,
                UUID(event.payload["call_id"]),
                plans_on=self._billing is not None,
            )
        elif event.kind in (BILLING_SYNC, EXTRA_MINUTES) and event.tenant_id:
            if self._billing is None:
                raise LookupError("payments are not set up in this worker")
            if event.kind == BILLING_SYNC:
                await payments.sync(self._database, self._billing, event.tenant_id)
            else:
                await payments.charge_extra_minutes(
                    self._database,
                    self._billing,
                    event.tenant_id,
                    UUID(event.payload["charge_id"]),
                )
        else:
            raise LookupError("no handler")

    def _pay_links(self) -> card_payments.PayLinks | None:
        if self._card_payments is None:
            return None
        return card_payments.PayLinks(self._origin, self._card_payments.mode)

    async def _claim(self, most: int) -> list[Event]:
        async with self._database.system_session() as session:
            rows = await session.execute(
                text("SELECT * FROM claim_outbox_events(:batch, :lease, :max_attempts)"),
                {"batch": most, "lease": LEASE, "max_attempts": MAX_ATTEMPTS},
            )
            return [Event(**row) for row in rows.mappings()]

    async def _finish(self, event: Event, error: str | None) -> None:
        async with self._database.system_session() as session:
            await session.execute(
                text("SELECT finish_outbox_event(:id, :attempt, :max_attempts, :error)"),
                {
                    "id": event.id,
                    "attempt": event.attempts,
                    "max_attempts": MAX_ATTEMPTS,
                    "error": error,
                },
            )


def build_worker(
    resources: Resources,
    settings: Settings,
    *,
    at_once: int = AT_ONCE,
    stop_seconds: float = STOP_SECONDS,
) -> OutboxWorker:
    if resources.database is None:
        raise SystemExit("DATABASE_URL is required")
    return OutboxWorker(
        resources.database,
        build_mailer(settings),
        settings.origin,
        lambda: resources.model,
        Limits.from_settings(settings),
        resources.embedder,
        calendars=resources.calendars,
        billing=resources.billing,
        card_payments=resources.card_payments,
        quickbooks=resources.quickbooks,
        zapier=resources.zapier,
        calls=resources.calls if resources.outbound else None,
        buying=resources.buying,
        signature=legal.signature(settings),
        at_once=at_once,
        stop_seconds=stop_seconds,
    )
