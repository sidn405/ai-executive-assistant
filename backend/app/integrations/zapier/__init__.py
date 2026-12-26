"""Telling Zapier that something happened, at the address one of the business's Zaps gave.

https://docs.zapier.com/integrations/build/hook-trigger
"""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx


class ZapierError(Exception):
    """Zapier couldn't be reached, or didn't take it. Worth trying again."""


def is_zapier(url: str) -> bool:
    """Only ever Zapier's own servers: a key must not make this site call other addresses."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and (host == "zapier.com" or host.endswith(".zapier.com"))
        and port in (None, 443)
        and parts.username is None
        and url.isascii()
        and url.isprintable()
        and "\\" not in url
    )


@dataclass(frozen=True)
class Zapier:
    app_url: str  # where an owner adds this site's app to their Zapier account
    transport: httpx.AsyncBaseTransport | None = None  # tests only

    async def tell(self, url: str, record: dict[str, Any]) -> bool:
        """False once the Zap is gone, so nothing more should be sent there."""
        if not is_zapier(url):
            return False
        async with httpx.AsyncClient(
            timeout=15.0, transport=self.transport, follow_redirects=False
        ) as client:
            try:
                response = await client.post(url, json=record)
            except httpx.HTTPError as error:
                raise ZapierError from error
        if response.status_code == 410:
            return False
        if response.status_code >= 300:
            raise ZapierError
        return True
