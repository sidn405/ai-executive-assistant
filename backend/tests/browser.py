"""The API as a browser sees it, against real PostgreSQL and Redis."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from random import randrange
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from app.config import TERMS_VERSION
from app.workers.outbox import OutboxWorker

ORIGIN = "http://localhost:5173"
PASSWORD = "correct horse battery"
NEW_PASSWORD = "another fine phrase"


def new_email() -> str:
    return f"{uuid4().hex}@example.com"


@dataclass
class Auth:
    """The running API with a stand-in for the mail worker."""

    app: FastAPI
    worker: OutboxWorker
    outbox: Path

    def browser(self, *, ip: str | None = None) -> AsyncClient:
        # A random address per browser keeps tests from sharing rate limits.
        ip = ip or f"10.{randrange(256)}.{randrange(256)}.{randrange(1, 255)}"
        return AsyncClient(
            transport=ASGITransport(app=self.app, client=(ip, 1)),
            base_url="http://localhost/api/v1/auth/",
            headers={"Origin": ORIGIN, "X-Requested-With": "vea"},
        )

    async def emails(self, to: str) -> list[dict[str, Any]]:
        while await self.worker.run_once():
            pass
        paths = sorted(self.outbox.glob("*.json"))
        return [m for m in (json.loads(p.read_text()) for p in paths) if m["to"] == to]

    async def link_token(self, to: str) -> str:
        match = re.search(r"#([\w-]+)", (await self.emails(to))[-1]["text"])
        assert match
        return match[1]

    async def verified(self, browser: AsyncClient, email: str) -> None:
        assert (await register(browser, email)).status_code == 204
        token = await self.link_token(email)
        response = await browser.post("verify-email", json={"token": token, "password": PASSWORD})
        assert response.status_code == 204


async def register(browser: AsyncClient, email: str, password: str = PASSWORD) -> Response:
    return await browser.post(
        "register",
        json={
            "email": email,
            "password": password,
            "full_name": "Test Person",
            "terms_version": TERMS_VERSION,
        },
    )


async def login(browser: AsyncClient, email: str, password: str = PASSWORD) -> Response:
    return await browser.post("login", json={"email": email, "password": password})
