"""Whether a password is in a known data breach, from Have I Been Pwned's list:
https://haveibeenpwned.com/API/v3#PwnedPasswords

Only the first 5 characters of the password's SHA-1 leave the site. Hundreds of passwords share
them; the answer lists the rest of each, and the comparison is made here. The service asks for no
key or account. `Add-Padding` hides from anyone watching the connection how long the answer was.
"""

import hashlib

import httpx
import structlog

log = structlog.get_logger()

ADDRESS = "https://api.pwnedpasswords.com/range/"


class PwnedPasswords:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            headers={"Add-Padding": "true", "User-Agent": "breached-password-check"},
            timeout=3,
            transport=transport,
        )

    async def has(self, password: str) -> bool:
        """False too when the service doesn't answer: nobody is kept out because of it."""
        digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
        try:
            response = await self._client.get(ADDRESS + digest[:5])
            response.raise_for_status()
            for line in response.text.splitlines():
                rest, _, count = line.strip().partition(":")
                if rest == digest[5:]:
                    return int(count) > 0  # padding has a count of 0
        except (httpx.HTTPError, ValueError) as error:
            log.warning("breach_check_failed", error_type=type(error).__name__)
        return False

    async def close(self) -> None:
        await self._client.aclose()
