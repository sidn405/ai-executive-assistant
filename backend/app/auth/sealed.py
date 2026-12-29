"""Sealing calendar credentials and authenticator keys, and signing the calendar sign-in's round
trip.

One secret, CALENDAR_CREDENTIALS_KEY, gives a key for each use. Sealed values are bound to
the business and connection, or the person, they belong to, so one can't be moved to another row and
still open.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = b"\x01"
STATE_SECONDS = 600


class SealError(Exception):
    """The value was changed, belongs elsewhere, or was sealed with another key."""


def decode_key(text: str) -> bytes:
    """The setting: 32 random bytes in base64."""
    try:
        key = base64.urlsafe_b64decode(text.strip() + "=" * (-len(text.strip()) % 4))
    except ValueError as error:
        raise ValueError("CALENDAR_CREDENTIALS_KEY must be base64") from error
    if len(key) != 32:
        raise ValueError("CALENDAR_CREDENTIALS_KEY must be 32 bytes")
    return key


def new_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def _derive(key: bytes, purpose: bytes) -> bytes:
    return HKDF(hashes.SHA256(), 32, salt=None, info=purpose).derive(key)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Sealer:
    def __init__(self, key: bytes) -> None:
        self._aead = AESGCM(_derive(key, b"calendar credentials"))
        self._people = AESGCM(_derive(key, b"authenticator keys"))
        self._mac = _derive(key, b"calendar sign-in state")

    def seal(self, value: dict[str, Any], tenant_id: UUID, connection_id: UUID) -> bytes:
        nonce = secrets.token_bytes(12)
        data = json.dumps(value, separators=(",", ":")).encode()
        return VERSION + nonce + self._aead.encrypt(nonce, data, _context(tenant_id, connection_id))

    def open(self, sealed: bytes, tenant_id: UUID, connection_id: UUID) -> dict[str, Any]:
        if sealed[:1] != VERSION:
            raise SealError
        try:
            data = self._aead.decrypt(sealed[1:13], sealed[13:], _context(tenant_id, connection_id))
        except InvalidTag as error:
            raise SealError from error
        value: dict[str, Any] = json.loads(data)
        return value

    def seal_code_key(self, code_key: bytes, user_id: UUID) -> bytes:
        nonce = secrets.token_bytes(12)
        return VERSION + nonce + self._people.encrypt(nonce, code_key, user_id.bytes)

    def open_code_key(self, sealed: bytes, user_id: UUID) -> bytes:
        if sealed[:1] != VERSION:
            raise SealError
        try:
            return self._people.decrypt(sealed[1:13], sealed[13:], user_id.bytes)
        except InvalidTag as error:
            raise SealError from error

    def sign_state(self, state: "SignInState") -> str:
        body = _b64(
            json.dumps(
                state.__dict__ | {"tenant_id": str(state.tenant_id), "user_id": str(state.user_id)}
            ).encode()
        )
        return body + "." + _b64(hmac.digest(self._mac, body.encode(), hashlib.sha256))

    def read_state(self, text: str, now: float | None = None) -> "SignInState":
        body, _, mac = text.partition(".")
        try:
            expected = hmac.digest(self._mac, body.encode(), hashlib.sha256)
            if not hmac.compare_digest(expected, _unb64(mac)):
                raise SealError
            raw = json.loads(_unb64(body))
            state = SignInState(
                provider=str(raw["provider"]),
                tenant_id=UUID(raw["tenant_id"]),
                user_id=UUID(raw["user_id"]),
                nonce=str(raw["nonce"]),
                expires=float(raw["expires"]),
            )
        except (ValueError, KeyError, TypeError) as error:
            raise SealError from error
        if state.expires < (now or time.time()):
            raise SealError
        return state

    def verifier(self, nonce: str) -> str:
        """The PKCE secret for one sign-in, made again from its nonce: nothing to store."""
        return _b64(hmac.digest(self._mac, b"pkce:" + nonce.encode(), hashlib.sha256))


@dataclass(frozen=True)
class SignInState:
    provider: str
    tenant_id: UUID
    user_id: UUID
    nonce: str
    expires: float

    @classmethod
    def new(cls, provider: str, tenant_id: UUID, user_id: UUID) -> "SignInState":
        return cls(
            provider, tenant_id, user_id, _b64(secrets.token_bytes(18)), time.time() + STATE_SECONDS
        )


def challenge(verifier: str) -> str:
    return _b64(hashlib.sha256(verifier.encode()).digest())


def _context(tenant_id: UUID, connection_id: UUID) -> bytes:
    return f"calendar:{tenant_id}:{connection_id}".encode()
