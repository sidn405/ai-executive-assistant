"""OAuth 2 sign-in with PKCE, and access tokens kept fresh, for Google and Microsoft calendars.

Only the refresh token is worth keeping: access tokens last about an hour. Token endpoint
answers are never logged or raised, as they contain the tokens themselves.
"""

import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

import httpx

from app.integrations.ports import CalendarError

EARLY = 60  # seconds before expiry that a token is renewed


class Tokens:
    def __init__(
        self,
        *,
        token_url: str,
        client_id: str,
        client_secret: str,
        stored: Mapping[str, Any],
        client: httpx.AsyncClient,
        scope: str | None = None,
    ) -> None:
        self._url, self._id, self._secret, self._scope = token_url, client_id, client_secret, scope
        self._client = client
        self._refresh = str(stored["refresh_token"])
        self._access = stored.get("access_token")
        self._expires = float(stored.get("expires_at") or 0)
        self.account = str(stored.get("account") or "")

    def stored(self) -> dict[str, Any]:
        return {
            "refresh_token": self._refresh,
            "access_token": self._access,
            "expires_at": self._expires,
            "account": self.account,
        }

    async def header(self, *, renew: bool = False) -> dict[str, str]:
        if renew or not self._access or time.time() > self._expires - EARLY:
            await self._renew()
        return {"Authorization": f"Bearer {self._access}"}

    async def _renew(self) -> None:
        form = {
            "grant_type": "refresh_token",
            "refresh_token": self._refresh,
            "client_id": self._id,
            "client_secret": self._secret,
        }
        if self._scope:
            form["scope"] = self._scope
        answer = await post_form(self._client, self._url, form)
        self._access = str(answer["access_token"])
        self._expires = time.time() + float(answer.get("expires_in", 3600))
        # Microsoft replaces the refresh token as it is used; Google keeps the same one.
        self._refresh = str(answer.get("refresh_token") or self._refresh)


async def post_form(client: httpx.AsyncClient, url: str, form: dict[str, str]) -> dict[str, Any]:
    try:
        response = await client.post(url, data=form, headers={"Accept": "application/json"})
    except httpx.HTTPError as error:
        raise CalendarError("unavailable") from error
    if response.status_code in (400, 401):
        # invalid_grant: revoked, expired or already used. The body is not kept.
        raise CalendarError("signed_out")
    if response.status_code == 429 or response.status_code >= 500:
        raise CalendarError("unavailable")
    if response.status_code != 200:
        raise CalendarError("unexpected")
    try:
        answer: dict[str, Any] = response.json()
        str(answer["access_token"])
    except (ValueError, KeyError, TypeError) as error:
        raise CalendarError("unexpected") from error
    return answer


def authorize_url(base: str, params: dict[str, str]) -> str:
    return f"{base}?{urlencode(params)}"


def check(status: int) -> None:
    """For calendar API answers."""
    if status < 300:
        return
    if status == 401:
        raise CalendarError("signed_out")
    if status in (404, 410):
        raise CalendarError("gone")
    if status in (409, 412):  # already exists; changed since it was read
        raise CalendarError("conflict")
    if status == 429 or status >= 500:
        raise CalendarError("unavailable")
    raise CalendarError("unexpected")


async def call(
    client: httpx.AsyncClient,
    tokens: Tokens,
    method: str,
    url: str,
    *,
    allowed_prefix: str,
    json: Any = None,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """One API request, renewing the access token once if it was refused."""
    if not url.startswith(allowed_prefix):
        raise CalendarError("unexpected")
    for renew in (False, True):
        try:
            response = await client.request(
                method,
                url,
                json=json,
                params=params,
                headers=(headers or {}) | await tokens.header(renew=renew),
            )
        except httpx.HTTPError as error:
            raise CalendarError("unavailable") from error
        if response.status_code != 401:
            break
    if len(response.content) > MAX_BYTES:
        raise CalendarError("unexpected")
    check(response.status_code)
    return response


MAX_BYTES = 10_000_000
