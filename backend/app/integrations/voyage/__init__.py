"""Voyage AI embeddings, through its web API (no SDK): https://docs.voyageai.com/reference/embeddings-api

Document text and searchers' questions are sent to Voyage. Only the numbers come back."""

import math
from collections.abc import Sequence

import httpx

from app.integrations.ports import EmbeddingError, EmbeddingKind

URL = "https://api.voyageai.com/v1/embeddings"
DIMENSIONS = 1024
BATCH = 128  # texts per request; Voyage allows up to 1,000


class VoyageEmbedder:
    provider = "voyage"
    dimensions = DIMENSIONS

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "voyage-4-lite",
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self._client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout, transport=transport
        )

    async def embed(self, texts: Sequence[str], kind: EmbeddingKind) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH):
            vectors += await self._batch(list(texts[start : start + BATCH]), kind)
        return vectors

    async def _batch(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        body = {
            "input": texts,
            "model": self.model,
            "input_type": kind,
            "output_dimension": DIMENSIONS,
            "output_dtype": "float",
            "truncation": True,  # a passage is far shorter than the limit; a long question isn't
        }
        try:
            response = await self._client.post(URL, json=body)
        except httpx.HTTPError as error:
            raise EmbeddingError(type(error).__name__) from error
        if response.status_code != 200:
            # The status only: the body can echo what was sent.
            raise EmbeddingError(f"status {response.status_code}")
        try:
            data = sorted(response.json()["data"], key=lambda item: item["index"])
            vectors = [[float(x) for x in item["embedding"]] for item in data]
        except (ValueError, KeyError, TypeError) as error:
            raise EmbeddingError("unexpected answer") from error
        if len(vectors) != len(texts) or any(len(v) != DIMENSIONS for v in vectors):
            raise EmbeddingError("unexpected answer")
        return [unit(v) for v in vectors]

    async def close(self) -> None:
        await self._client.aclose()


def unit(vector: list[float]) -> list[float]:
    length = math.sqrt(sum(x * x for x in vector))
    if not math.isfinite(length) or length == 0:
        raise EmbeddingError("unexpected answer")
    return [x / length for x in vector]
