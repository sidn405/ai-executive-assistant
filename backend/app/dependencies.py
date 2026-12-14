"""Connections shared for the life of the process."""

from dataclasses import dataclass

from redis.asyncio import Redis

from app.config import Settings
from app.database import Database


@dataclass
class Resources:
    database: Database | None
    redis: Redis | None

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
        return cls(database=database, redis=redis)

    async def close(self) -> None:
        if self.redis:
            await self.redis.aclose()
        if self.database:
            await self.database.close()
