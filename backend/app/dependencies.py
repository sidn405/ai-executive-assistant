"""Connections shared for the life of the process."""

import asyncio
from dataclasses import dataclass, field

from redis.asyncio import Redis

from app.config import Settings
from app.database import Database
from app.integrations.anthropic.model import ClaudeModel
from app.integrations.calendars import CalendarProviders
from app.integrations.mock.broken import SwitchedOffModel
from app.integrations.mock.embedder import MockEmbedder
from app.integrations.mock.model import MockModel
from app.integrations.ports import CallProvider, Embedder, LanguageModel
from app.integrations.twilio.calls import TwilioCalls
from app.integrations.voyage import VoyageEmbedder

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


@dataclass
class Resources:
    database: Database | None
    redis: Redis | None
    model: LanguageModel
    calls: CallProvider
    embedder: Embedder | None = None
    calendars: CalendarProviders = field(default_factory=lambda: CalendarProviders(None))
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
        if self.redis:
            await self.redis.aclose()
        if self.database:
            await self.database.close()
