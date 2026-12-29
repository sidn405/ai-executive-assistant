"""Connections shared for the life of the process."""

import asyncio
from dataclasses import dataclass, field

from redis.asyncio import Redis

from app.auth.sealed import Sealer, decode_key
from app.config import Settings
from app.database import Database
from app.integrations.anthropic.model import ClaudeModel
from app.integrations.calendars import CalendarProviders
from app.integrations.mock.billing import MockBilling
from app.integrations.mock.books import MockBooks
from app.integrations.mock.broken import SwitchedOffModel
from app.integrations.mock.card_payments import MockCardPayments
from app.integrations.mock.embedder import MockEmbedder
from app.integrations.mock.model import MockModel
from app.integrations.ports import (
    BillingProvider,
    Books,
    BreachedPasswords,
    CallProvider,
    CardPayments,
    Embedder,
    LanguageModel,
    MailNotices,
)
from app.integrations.pwned import PwnedPasswords
from app.integrations.quickbooks import QuickBooks
from app.integrations.resend.notices import ResendNotices
from app.integrations.sentry import Sentry
from app.integrations.stripe.billing import StripeBilling
from app.integrations.stripe.connect import StripeConnect
from app.integrations.twilio.calls import TwilioCalls
from app.integrations.voyage import VoyageEmbedder
from app.integrations.zapier import Zapier
from app.services.numbers import Buying
from app.services.quickbooks import QuickBooksAccess
from app.utils.alerts import Alerts

# How long replies in progress may take to finish when the server stops.
DRAIN_SECONDS = 8


def build_model(settings: Settings) -> LanguageModel:
    if settings.fault_claude_off:
        return SwitchedOffModel()
    if settings.llm_provider == "mock":
        return MockModel()
    if settings.anthropic_api_key is None:
        raise ValueError("ANTHROPIC_API_KEY is required")
    return ClaudeModel.connect(
        settings.anthropic_api_key.get_secret_value(),
        model=settings.llm_model_chat,
        effort=settings.llm_effort_chat,
    )


def build_alerts(settings: Settings) -> Alerts | None:
    """None: faults are only written to the log."""
    if settings.sentry_dsn is None:
        return None
    return Alerts(Sentry(settings.sentry_dsn.get_secret_value(), environment=settings.app_env))


def build_calls(settings: Settings) -> CallProvider:
    if settings.telephony_provider == "mock":
        return TwilioCalls.mock()
    if not (settings.twilio_account_sid and settings.twilio_auth_token):
        raise ValueError("TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN are required")
    api_key = (
        (settings.twilio_api_key_sid, settings.twilio_api_key_secret.get_secret_value())
        if settings.twilio_api_key_sid and settings.twilio_api_key_secret
        else None
    )
    return TwilioCalls(
        settings.twilio_account_sid,
        settings.twilio_auth_token.get_secret_value(),
        api_key=api_key,
    )


def build_embedder(settings: Settings) -> Embedder | None:
    """None when embeddings are off: document search then uses words alone."""
    if settings.embeddings_provider == "mock":
        return MockEmbedder()
    if settings.embeddings_provider == "voyage":
        if settings.voyage_api_key is None:
            raise ValueError("VOYAGE_API_KEY is required")
        return VoyageEmbedder(
            settings.voyage_api_key.get_secret_value(), model=settings.voyage_model
        )
    return None


def build_billing(settings: Settings) -> BillingProvider | None:
    """None when payments are off: nobody can subscribe, and no new business has to."""
    if settings.billing_provider == "mock":
        return MockBilling()
    if settings.billing_provider == "stripe":
        if not (settings.stripe_secret_key and settings.stripe_webhook_secret):
            raise ValueError("STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET are required")
        return StripeBilling(
            settings.stripe_secret_key.get_secret_value(),
            settings.stripe_webhook_secret.get_secret_value(),
        )
    return None


def build_card_payments(settings: Settings) -> CardPayments | None:
    """None when customers can't pay businesses online."""
    if settings.billing_provider == "mock":
        return MockCardPayments()
    secret = settings.stripe_connect_webhook_secret
    if settings.billing_provider == "stripe" and settings.stripe_secret_key and secret:
        return StripeConnect(
            settings.stripe_secret_key.get_secret_value(), secret.get_secret_value()
        )
    return None


def build_quickbooks(settings: Settings) -> QuickBooksAccess | None:
    """None when it isn't set up on this site."""
    key, mode = settings.calendar_credentials_key, settings.quickbooks_mode
    if mode == "off" or key is None:
        return None
    books: Books
    if mode == "mock":
        books = MockBooks()
    else:
        if not (settings.quickbooks_client_id and settings.quickbooks_client_secret):
            raise ValueError("QUICKBOOKS_CLIENT_ID and QUICKBOOKS_CLIENT_SECRET are required")
        books = QuickBooks(
            settings.quickbooks_client_id,
            settings.quickbooks_client_secret.get_secret_value(),
            mode=mode,
        )
    return QuickBooksAccess(books, Sealer(decode_key(key.get_secret_value())))


@dataclass
class Resources:
    database: Database | None
    redis: Redis | None
    model: LanguageModel
    calls: CallProvider
    embedder: Embedder | None = None
    calendars: CalendarProviders = field(default_factory=lambda: CalendarProviders(None))
    billing: BillingProvider | None = None
    card_payments: CardPayments | None = None
    mail_notices: MailNotices | None = None  # None: what became of emails isn't known
    quickbooks: QuickBooksAccess | None = None
    zapier: Zapier | None = None
    sealer: Sealer | None = None  # None: two-step sign-in can't be set up
    breached: BreachedPasswords | None = None  # None: not checked
    number_limit: int = 0  # numbers the site may buy, for every business together
    number_fallback_url: str | None = None
    outbound: bool = False  # whether this site calls customers
    running: set[asyncio.Task[None]] = field(default_factory=set)  # replies being written

    @classmethod
    def from_settings(cls, settings: Settings) -> "Resources":
        database = (
            Database(settings.database_url.get_secret_value()) if settings.database_url else None
        )
        redis = (
            Redis.from_url(
                settings.redis_url.get_secret_value(), socket_timeout=2, socket_connect_timeout=2
            )
            if settings.redis_url
            else None
        )
        return cls(
            database=database,
            redis=redis,
            model=build_model(settings),
            calls=build_calls(settings),
            embedder=build_embedder(settings),
            calendars=CalendarProviders.from_settings(settings),
            billing=build_billing(settings),
            card_payments=build_card_payments(settings),
            quickbooks=build_quickbooks(settings),
            zapier=Zapier(settings.zapier_app_url) if settings.zapier_app_url else None,
            sealer=(
                Sealer(decode_key(settings.calendar_credentials_key.get_secret_value()))
                if settings.calendar_credentials_key
                else None
            ),
            breached=PwnedPasswords() if settings.breached_password_check else None,
            number_limit=settings.phone_number_limit,
            number_fallback_url=settings.twilio_fallback_url,
            outbound=settings.outbound_calls,
            mail_notices=(
                ResendNotices(settings.resend_webhook_secret.get_secret_value())
                if settings.resend_webhook_secret
                else None
            ),
        )

    @property
    def buying(self) -> Buying:
        return Buying(
            self.calls,
            self.number_limit,
            self.number_fallback_url,
            sells_plans=self.billing is not None,
        )

    async def close(self) -> None:
        if self.running:
            _, unfinished = await asyncio.wait(self.running, timeout=DRAIN_SECONDS)
            for task in unfinished:
                task.cancel()
            await asyncio.gather(*unfinished, return_exceptions=True)
        await self.model.close()
        if self.embedder:
            await self.embedder.close()
        if self.billing:
            await self.billing.close()
        if self.card_payments:
            await self.card_payments.close()
        if self.breached:
            await self.breached.close()
        if self.redis:
            await self.redis.aclose()
        if self.database:
            await self.database.close()
