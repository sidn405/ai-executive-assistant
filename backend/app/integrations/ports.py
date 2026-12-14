"""Interfaces the services depend on. Adapters live in `integrations/<provider>/`."""

from typing import Protocol


class TransactionalMailer(Protocol):
    async def send(self, *, to: str, subject: str, text: str) -> None:
        """Deliver one email, or raise so that the outbox retries it."""
        ...
