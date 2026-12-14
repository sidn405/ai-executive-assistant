"""Password rules and Argon2id hashing."""

import asyncio
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_LENGTH = 12
MAX_LENGTH = 128  # bounds the work an anonymous request can cause

_hasher = PasswordHasher()  # library defaults follow RFC 9106
# Checked when no account matches, so a wrong email takes as long as a wrong password.
_DUMMY_HASH = _hasher.hash("no account has this password")
# Each hash uses 64 MiB, so a burst of sign-ins must queue rather than exhaust memory.
_threads = ThreadPoolExecutor(max_workers=4, thread_name_prefix="argon2")

# Widely used passwords that pass the length rule. Stems also catch "password1234!".
_COMMON_STEMS = (
    "password", "passw0rd", "p@ssword", "p@ssw0rd", "qwerty", "qwertz", "azerty", "1q2w3e4r",
    "letmein", "iloveyou", "administrator", "changeme", "welcome", "trustno1", "superman",
    "sunshine", "princess", "football", "baseball", "1234567890", "0987654321", "abcdefghij",
)  # fmt: skip


def password_problem(password: str, *, email: str = "") -> str | None:
    """Why this password is not acceptable, in words for the person choosing it."""
    if len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if len(password) > MAX_LENGTH:
        return f"Use at most {MAX_LENGTH} characters."
    folded = _normalise(password).casefold()
    if len(set(folded)) < 5:
        return "Use more varied characters."
    remainder = folded
    for stem in _COMMON_STEMS:
        remainder = remainder.replace(stem, "")
    if len(remainder) < 6 and remainder != folded:
        return "This password is too common. A few unrelated words work well."
    name = email.split("@")[0].casefold()
    if len(name) >= 4 and name in folded and len(folded) - len(name) < 8:
        return "Don't base the password on your email address."
    return None


def _normalise(password: str) -> str:
    # The same characters can be typed as different bytes on different keyboards.
    return unicodedata.normalize("NFKC", password)


async def hash_password(password: str) -> str:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_threads, _hasher.hash, _normalise(password))


async def verify_password(password_hash: str | None, password: str) -> bool:
    def verify() -> bool:
        try:
            return _hasher.verify(password_hash or _DUMMY_HASH, _normalise(password))
        except (VerificationError, InvalidHashError):
            return False

    matches = await asyncio.get_running_loop().run_in_executor(_threads, verify)
    return matches and password_hash is not None
