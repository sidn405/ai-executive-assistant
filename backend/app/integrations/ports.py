"""Interfaces the services depend on. Adapters live in `integrations/<provider>/`."""

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from decimal import ROUND_UP, Decimal
from typing import Any, Literal, Protocol
from uuid import UUID

Block = dict[str, Any]
# "cut_short" means the reply hit a length limit.
Stop = Literal["end", "tool_use", "cut_short", "refusal"]
Failure = Literal["timeout", "busy", "unavailable", "setup"]


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ModelRequest:
    platform_rules: str  # the same for every business, so it can be cached for all of them
    business_settings: str
    tools: Sequence[ToolDefinition]
    messages: Sequence[Block]


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class Charge:
    model: str
    metric: str
    quantity: int
    unit_cost_micros: Decimal  # millionths of a US dollar for one unit

    @property
    def cost_micros(self) -> int:
        return int((self.quantity * self.unit_cost_micros).to_integral_value(ROUND_UP))


@dataclass(frozen=True)
class ModelReply:
    """Blocks are kept exactly as given, because the provider must get them back unchanged."""

    content: list[Block]
    stop: Stop
    charges: list[Charge] = field(default_factory=list)


class ModelError(Exception):
    """`may_have_cost` is true when the provider could bill for a reply that never arrived."""

    def __init__(self, failure: Failure, *, may_have_cost: bool) -> None:
        super().__init__(failure)
        self.failure = failure
        self.may_have_cost = may_have_cost


class LanguageModel(Protocol):
    provider: str

    def most_it_can_cost(self, request: ModelRequest) -> int:
        """An upper estimate in millionths of a US dollar, held while the call runs."""
        ...

    def stream(self, request: ModelRequest) -> AsyncIterator[TextDelta | ModelReply]:
        """Text as it is written, then the complete reply last. Raises `ModelError`."""
        ...

    async def close(self) -> None: ...


# What happens on a live call, whatever the provider calls it.


@dataclass(frozen=True)
class Started:
    session_id: str
    call_sid: str
    account_sid: str
    dialled: str
    reconnected: bool


@dataclass(frozen=True)
class Said:
    text: str


@dataclass(frozen=True)
class Interrupted:
    heard: str  # what the caller had heard of the reply when they started talking


@dataclass(frozen=True)
class Pressed:
    digit: str  # on the keypad; only sent when the call was connected with `keypad`


@dataclass(frozen=True)
class Other:
    kind: str  # info, error, a partial prompt, or anything Twilio adds later


CallEvent = Started | Said | Interrupted | Pressed | Other


@dataclass(frozen=True)
class Voice:
    """The assistant's voice as the owner chose it. A provider uses the nearest voice it has."""

    gender: str  # female, male
    accent: str | None  # e.g. american; None for the language's usual one


class CallRefused(Exception):
    """The telephone service refused to place a call, so nobody was rung."""


@dataclass(frozen=True)
class AvailableNumber:
    e164: str
    place: str | None  # such as "Chicago, IL"


class NumberUnavailable(Exception):
    """Someone else has the number, or it can't be had. Nothing was bought."""


class NumberRefused(Exception):
    """The telephone service won't sell us numbers at the moment, for a reason about our account.
    Nothing was bought. `code` is its own number for the reason."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class CallProvider(Protocol):
    """A telephone service that sends us signed requests and takes instructions in reply."""

    name: str

    def is_signed(self, url: str, params: Mapping[str, str], signature: str) -> bool:
        """True only if the provider signed exactly this address and these fields."""
        ...

    def is_ours(self, account_id: str) -> bool:
        """True if the request names our own account at the provider."""
        ...

    def connect(
        self,
        *,
        greeting: str,
        language: str,
        voice: Voice,
        relay_url: str,
        action_url: str,
        keypad: bool = False,
        line: str | None = None,
    ) -> str:
        """The reply that greets the caller and opens a live conversation at `relay_url`. With
        `keypad`, key presses are passed on too. `line` is the business's number, needed when it
        isn't the number that was dialled."""
        ...

    async def point_number(
        self, e164: str, *, voice_url: str, fallback_url: str | None, keep_fallback: bool = False
    ) -> str:
        """Sends calls to `e164`, a number in our provider account, to `voice_url`, and to
        `fallback_url` when that does not answer. `keep_fallback`
        leaves the latter as it is. Returns the provider's id for the number. Raises LookupError
        if the account has no such number."""
        ...

    async def available_numbers(
        self, *, area_code: str | None = None, exact: str | None = None
    ) -> list[AvailableNumber]:
        """US local numbers for sale that take calls and need no registered address: a few in an
        area code, or the one number given if it is among them."""
        ...

    async def buy_number(
        self, e164: str, *, reference: str, voice_url: str, fallback_url: str | None
    ) -> str:
        """Buys the number, which costs money every month, and sends its calls to `voice_url`.
        Returns the provider's id. Asked again with the same `reference`, it finds the number
        already bought and buys nothing. Raises NumberUnavailable or NumberRefused."""
        ...

    async def give_up_number(self, e164: str, *, reference: str) -> bool:
        """Gives back the number bought with this `reference`, for good. False if we don't have
        it. Never one that was bought any other way."""
        ...

    def say_and_hang_up(self, text: str, *, language: str) -> str:
        """The reply that reads `text` aloud to the caller and ends the call."""
        ...

    def hang_up(self) -> str:
        """The reply that ends the call."""
        ...

    def take_message(self, *, prompt: str, language: str, action_url: str) -> str:
        """The reply that reads `prompt`, then sends what the caller says, as text, to
        `action_url`. The provider recognises the speech; nothing is recorded."""
        ...

    def ask_digits(self, *, prompt: str, language: str, action_url: str) -> str:
        """The reply that reads `prompt`, then sends what is typed on the keypad, up to the pound
        key, to `action_url`, even if nothing was."""
        ...

    def transfer(
        self, *, number: str, action_url: str, ring_seconds: int, shown: str | None = None
    ) -> str:
        """The reply that rings `number` and connects the caller if it answers. The provider asks
        `action_url` what to do once that call ends or goes unanswered. `shown` is the number to
        show; without it, the caller's own."""
        ...

    async def place_call(self, *, to: str, line: str, answer_url: str, status_url: str) -> str:
        """Rings `to` from `line`, a number of ours, and returns the provider's id for the call.
        `answer_url` is asked what to do once a person or a machine has answered, and
        `status_url` is told how the call ended. The provider doesn't notice a repeat, so this
        must never be tried twice. Raises CallRefused if it certainly placed no call."""
        ...


@dataclass(frozen=True)
class Attachment:
    filename: str
    content: bytes
    content_type: str


@dataclass(frozen=True)
class BulkEmail:
    to: str
    subject: str
    text: str
    html: str
    # Where a mail program may tell us that someone wants no more. None: it offers no such button.
    unsubscribe_url: str | None
    # Ids the provider repeats in its notices about this email. Not shown to its reader.
    labels: dict[str, str] = field(default_factory=dict)


MOST_AT_ONCE = 100  # emails in one `send_many`


class TransactionalMailer(Protocol):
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
        """Deliver one email, or raise so that the outbox retries it. `sender_name` replaces the
        name shown on the app's own sending address; the address itself never changes."""
        ...


class Mailer(TransactionalMailer, Protocol):
    async def send_many(
        self,
        emails: Sequence[BulkEmail],
        *,
        idempotency_key: str,
        sender_name: str,
        reply_to: str | None,
    ) -> set[int]:
        """Deliver up to `MOST_AT_ONCE`, one to each person. Returns the positions of those the
        provider refused, or raises when none were taken."""
        ...


Outcome = Literal["bounced", "blocked", "complained"]


@dataclass(frozen=True)
class MailNotice:
    """What the provider says became of one newsletter email, by the labels we gave it. bounced:
    the address doesn't work. blocked: the provider refuses it because of an earlier email.
    complained: the reader marked it as spam."""

    outcome: Outcome
    tenant_id: UUID
    send_id: UUID


class MailNotices(Protocol):
    def read_notice(self, payload: bytes, headers: Mapping[str, str]) -> MailNotice | None:
        """None for a notice of no interest here. Raises `InvalidSignature` before looking at
        anything unsigned."""
        ...


EmbeddingKind = Literal["document", "query"]


class EmbeddingError(Exception):
    """The embeddings provider couldn't be reached or answered wrongly. Search falls back to
    words alone; an indexing job is retried."""


class Embedder(Protocol):
    """Turns text into numbers that are close when the meanings are close."""

    provider: str
    model: str
    dimensions: int

    async def embed(self, texts: Sequence[str], kind: EmbeddingKind) -> list[list[float]]:
        """One unit-length vector per text, in order."""
        ...

    async def close(self) -> None: ...


CalendarProvider = Literal["apple", "google", "microsoft", "mock"]
# signed_out: the provider refused the credentials; nothing more is tried until reconnected.
# gone: the calendar or event no longer exists. conflict: changed there since it was read.
CalendarFailure = Literal["signed_out", "gone", "conflict", "unavailable", "unexpected"]


class CalendarError(Exception):
    """Carries a failure kind only: provider answers can contain event details."""

    def __init__(self, failure: CalendarFailure) -> None:
        super().__init__(failure)
        self.failure = failure


@dataclass(frozen=True)
class CalendarInfo:
    id: str
    name: str
    writable: bool


@dataclass(frozen=True)
class CalendarEvent:
    """One occurrence. A repeating event comes as one of these per occurrence."""

    id: str
    starts_at: datetime
    ends_at: datetime
    busy: bool  # false for "free" or cancelled events, and all-day events not marked busy
    etag: str | None = None


@dataclass(frozen=True)
class EventDraft:
    """An appointment as written to the owner's calendar. `key` is the appointment's id, which
    providers use to make a repeated create find the event already there."""

    key: UUID
    title: str
    description: str
    starts_at: datetime
    ends_at: datetime
    tentative: bool


class CalendarClient(Protocol):
    """The owner's own calendar account. Times are timezone-aware; ids are the provider's."""

    provider: CalendarProvider

    async def calendars(self) -> list[CalendarInfo]: ...

    async def events(
        self, calendar_id: str, start: datetime, end: datetime, zone: tzinfo
    ) -> list[CalendarEvent]:
        """Occurrences overlapping [start, end). `zone` places times written without one."""
        ...

    async def get(self, calendar_id: str, event_id: str, zone: tzinfo) -> CalendarEvent | None:
        """None when the event was deleted."""
        ...

    async def create(self, calendar_id: str, draft: EventDraft) -> CalendarEvent: ...

    async def update(
        self, calendar_id: str, event_id: str, draft: EventDraft, etag: str | None
    ) -> CalendarEvent:
        """`CalendarError("conflict")` if `etag` no longer matches."""
        ...

    async def delete(self, calendar_id: str, event_id: str) -> None:
        """Already gone is not an error."""
        ...

    def credentials(self) -> dict[str, Any]:
        """What to store to reconnect. Can change after any call, when a token is refreshed."""
        ...

    async def close(self) -> None: ...


@dataclass(frozen=True)
class PaidSubscription:
    """A subscription as the payment provider has it now."""

    id: str
    tenant_id: str | None  # as we labelled it when it was made
    plan_key: str | None
    price_cents: int
    status: Literal["active", "past_due", "ended"]
    started_at: datetime  # its monthly periods are counted from here
    period_starts_at: datetime
    period_ends_at: datetime
    ends_at: datetime | None  # when a cancelled one stops, or stopped


@dataclass(frozen=True)
class BillingNotice:
    """The provider says something changed. What it changed to is always asked for, never taken
    from here, so late, repeated and out-of-order notices are harmless."""

    id: str
    tenant_id: str


class BillingError(Exception):
    def __init__(self, failure: Literal["declined", "unavailable"]) -> None:
        super().__init__(failure)
        self.failure = failure


class InvalidSignature(Exception):
    pass


@dataclass(frozen=True)
class AccountState:
    """A business's own account at the payment provider, as it is now."""

    submitted: bool  # the owner finished giving their details
    ready: bool  # it may take card payments


# The bank asks about a payment, takes the money and wants an answer, has the answer, has decided.
Dispute = Literal["asked", "open", "waiting", "lost", "won"]


@dataclass(frozen=True)
class CardPayment:
    """One payment page for an invoice, as the provider has it now."""

    session_id: str
    document_id: str | None  # as we labelled it when it was made
    status: Literal["open", "processing", "paid", "expired"]
    url: str | None  # while open
    amount_cents: int
    currency: str
    payment_id: str | None = None
    refunded_cents: int = 0
    disputed: bool = False  # the customer's bank holds the money or took it back
    dispute: Dispute | None = None
    answer_by: datetime | None = None  # while the bank waits for the business


@dataclass(frozen=True)
class CardNotice:
    """Something changed in a business's account. As with `BillingNotice`, what it changed to is
    always asked for. With neither a session nor a payment, the account itself changed."""

    id: str
    account_id: str
    session_id: str | None = None
    payment_id: str | None = None


class CardPayments(Protocol):
    """Customers paying a business, into the business's own account. Card details are typed on the
    provider's page and never reach this application. Every method that contacts the provider raises
    `BillingError`."""

    @property
    def name(self) -> str: ...

    @property
    def mode(self) -> Literal["mock", "test", "live"]:
        """Only `live` takes real money."""
        ...

    def read_notice(self, payload: bytes, signature: str) -> CardNotice | None:
        """None for a notice of no interest here. Raises `InvalidSignature` before looking at
        anything unsigned."""
        ...

    async def create_account(self, *, tenant_id: UUID, name: str, email: str, again: str) -> str:
        """`again` tells a wanted new account from a repeat of the same request."""
        ...

    async def onboarding(self, account_id: str, *, done_url: str, again_url: str) -> str:
        """The provider's page where the owner gives their details. It works once, for minutes."""
        ...

    async def account(self, account_id: str) -> AccountState | None:
        """None when the account is closed or no longer lets us in."""
        ...

    async def start(
        self,
        *,
        account_id: str,
        document_id: UUID,
        amount_cents: int,
        currency: str,
        description: str,
        fee_cents: int,
        paid_url: str,
        back_url: str,
    ) -> CardPayment:
        """A payment page that stays open for about an hour."""
        ...

    async def payment(self, account_id: str, session_id: str) -> CardPayment: ...

    async def expire(self, account_id: str, session_id: str) -> None:
        """Closes an open page. Does nothing if it was paid or closed meanwhile."""
        ...

    async def close(self) -> None: ...


class BillingProvider(Protocol):
    """Takes payment for subscriptions. Card details never reach this application. Every method
    that contacts the provider raises `BillingError`."""

    @property
    def name(self) -> str: ...

    @property
    def mode(self) -> Literal["mock", "test", "live"]:
        """Only `live` takes real money."""
        ...

    def read_notice(self, payload: bytes, signature: str) -> BillingNotice | None:
        """None for a notice that doesn't concern a subscription of ours. Raises
        `InvalidSignature` before looking at anything unsigned."""
        ...

    async def create_customer(self, *, tenant_id: UUID, name: str, email: str) -> str: ...

    async def checkout(
        self,
        *,
        customer_id: str,
        tenant_id: UUID,
        plan_key: str,
        plan_name: str,
        price_cents: int,
        paid_url: str,
        back_url: str,
    ) -> str:
        """The provider's payment page for a new subscription. Any earlier page for this customer
        stops working, so two can't both be paid."""
        ...

    async def subscription(self, customer_id: str) -> PaidSubscription | None:
        """The one in force, else the latest that ended. Never one whose first payment is
        unfinished."""
        ...

    async def upgrade_cost(
        self, subscription_id: str, *, plan_key: str, plan_name: str, price_cents: int
    ) -> int:
        """Cents due now for changing plan in the middle of the period."""
        ...

    async def change_plan(
        self,
        subscription_id: str,
        *,
        plan_key: str,
        plan_name: str,
        price_cents: int,
        charge_now: bool,
    ) -> None:
        """With `charge_now` the difference is paid at once, and nothing changes if that fails.
        Without it, the new price starts with the next period."""
        ...

    async def set_cancelled(self, subscription_id: str, cancelled: bool) -> None:
        """Whether it stops at the end of the period already paid for."""
        ...

    async def portal(self, customer_id: str, back_url: str) -> str:
        """The provider's page for changing the card and seeing invoices."""
        ...

    async def charge_extra_minutes(
        self,
        *,
        charge_id: UUID,
        customer_id: str,
        subscription_id: str,
        minutes: int,
        minute_cents: int,
        description: str,
    ) -> str:
        """Adds them to the renewal's invoice, or bills them alone if the subscription ended.
        Repeating it with the same `charge_id` charges once. Returns the provider's id."""
        ...

    async def close(self) -> None: ...


class BooksError(Exception):
    """signed_out: the owner has to connect again. unavailable: worth trying again. refused: the
    provider won't take it as it is; `code` is its own number for why."""

    def __init__(
        self, reason: Literal["signed_out", "unavailable", "refused"], code: str | None = None
    ) -> None:
        super().__init__(reason)
        self.reason, self.code = reason, code


@dataclass(frozen=True)
class BooksCompany:
    name: str
    currency: str | None  # None when the provider doesn't say
    charges_sales_tax: bool


@dataclass(frozen=True)
class BooksLine:
    description: str
    quantity: Decimal
    unit_price_cents: int
    total_cents: int


@dataclass(frozen=True)
class BooksInvoice:
    number: str
    customer_id: str
    item_id: str
    issued_on: date
    due_on: date | None
    lines: Sequence[BooksLine]
    tax_cents: int
    note: str  # only the business sees it; it holds our own id for the invoice


@dataclass(frozen=True)
class BooksState:
    """An invoice as the provider has it now."""

    id: str
    total_cents: int
    balance_cents: int
    note: str


class BooksClient(Protocol):
    """One business's own accounts. Every method raises `BooksError`. A repeated `again` makes
    nothing twice."""

    def credentials(self) -> dict[str, Any]:
        """To store after use: signing in again replaces them."""
        ...

    async def company(self) -> BooksCompany: ...

    async def customer(self, *, name: str, email: str | None, phone: str | None, again: str) -> str:
        """The id of the one with this name, unless its email address is another; else of one
        made now."""
        ...

    async def item(self) -> str:
        """What invoice lines are sold as: the usual service item, made if there is none."""
        ...

    async def find_invoice(self, number: str) -> BooksState | None: ...

    async def invoice(self, invoice_id: str) -> BooksState | None: ...

    async def add_invoice(self, invoice: BooksInvoice, *, again: str) -> BooksState: ...

    async def pay(
        self, *, invoice_id: str, customer_id: str, amount_cents: int, day: date, again: str
    ) -> str: ...

    async def void(self, invoice_id: str) -> None: ...

    async def revoke(self) -> None:
        """Ends the app's access."""
        ...

    async def close(self) -> None: ...


class Books(Protocol):
    @property
    def mode(self) -> Literal["mock", "sandbox", "live"]: ...

    def sign_in_url(self, *, redirect_uri: str, state: str, tenant_id: UUID) -> str: ...

    async def sign_in(self, *, code: str, redirect_uri: str, company_id: str) -> BooksClient: ...

    def client(self, company_id: str, stored: dict[str, Any]) -> BooksClient: ...


class BreachedPasswords(Protocol):
    async def has(self, password: str) -> bool:
        """Whether it is in a known data breach. False when that can't be found out."""
        ...

    async def close(self) -> None: ...
