"""A development mock of an embeddings provider. MOCK: its numbers come from the words of the
text (similar words, similar numbers), not from meaning. Refused in production."""

import hashlib
import math
import re
from collections.abc import Sequence

from app.integrations.ports import EmbeddingKind

DIMENSIONS = 1024
WORD = re.compile(r"[a-z0-9]+")
ENDINGS = ("ing", "ed", "es", "s")


class MockEmbedder:
    provider = "mock"
    model = "mock-words"
    dimensions = DIMENSIONS

    def __init__(self) -> None:
        self.calls: list[tuple[EmbeddingKind, int]] = []  # what was asked, for tests

    async def embed(self, texts: Sequence[str], kind: EmbeddingKind) -> list[list[float]]:
        self.calls.append((kind, len(texts)))
        return [vector(text) for text in texts]

    async def close(self) -> None:
        pass


def vector(text: str) -> list[float]:
    numbers = [0.0] * DIMENSIONS
    for word in WORD.findall(text.lower()):
        stem = next((word[: -len(e)] for e in ENDINGS if word.endswith(e) and len(word) > 4), word)
        digest = hashlib.blake2b(stem.encode(), digest_size=4).digest()
        index = int.from_bytes(digest[:2], "big") % DIMENSIONS
        numbers[index] += 1.0 if digest[2] % 2 else -1.0
    if not any(numbers):  # no words: any fixed direction will do
        numbers[0] = 1.0
    length = math.sqrt(sum(x * x for x in numbers))
    return [x / length for x in numbers]
