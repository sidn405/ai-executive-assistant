"""Six-digit codes from an authenticator app (RFC 6238: SHA-1, 30 seconds)."""

import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import quote

STEP_SECONDS = 30


def new_key() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def decode_key(text: str) -> bytes:
    """The setting: at least 16 random bytes in base32, as authenticator apps take it."""
    clean = "".join(text.split()).upper()
    key = base64.b32decode(clean + "=" * (-len(clean) % 8))
    if len(key) < 16:
        raise ValueError("too short")
    return key


def code_at(key: bytes, step: int) -> str:
    digest = hmac.digest(key, step.to_bytes(8, "big"), hashlib.sha1)
    offset = digest[-1] & 15
    number = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def matching_step(key: bytes, code: str, now: float | None = None) -> int | None:
    """The time step the code belongs to, allowing a clock one step off, or None."""
    step = int((time.time() if now is None else now) // STEP_SECONDS)
    for candidate in (step, step - 1, step + 1):
        if hmac.compare_digest(code_at(key, candidate).encode(), code.encode()):
            return candidate
    return None


def setup_link(key: str, account: str, issuer: str = "Assistant admin") -> str:
    """What an authenticator app opens or scans."""
    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={key}&issuer={quote(issuer)}"
