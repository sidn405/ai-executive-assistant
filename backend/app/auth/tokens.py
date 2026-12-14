"""Random bearer tokens for cookies and email links. Only their hashes are stored."""

import hashlib
import secrets


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    # A fast hash is right here: the token is 256 random bits, so it cannot be guessed.
    return hashlib.sha256(token.encode()).digest()
