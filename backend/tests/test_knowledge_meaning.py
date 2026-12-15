"""Searching documents by meaning: the background job, the merged ranking, falling back to
words, isolation, settings, and the Voyage adapter (against a fake server, never the real one)."""

import asyncio
import json
import math
from collections.abc import AsyncIterator, Sequence
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.config import Settings
from app.database import Database
from app.dependencies import build_embedder
from app.integrations.mock.embedder import MockEmbedder
from app.integrations.ports import EmbeddingError, EmbeddingKind
from app.integrations.voyage import VoyageEmbedder
from app.models import KnowledgeChunk
from app.services import knowledge_documents
from app.services.spending import Limits
from app.workers.outbox import OutboxWorker
from tests.browser import ORIGIN, Auth
from tests.shop import Shop, open_shop
from tests.test_knowledge import fixture, found, upload

# Words that mean the same thing share a number, so this fake finds meaning that words miss.
CONCEPTS = {
    "home": ("home", "nobody", "someone", "present", "away"),
    "key": ("key", "lockbox", "code", "door", "spare"),
    "tidy": ("tidy", "clutter", "laundry", "clothes", "toys", "pick"),
    "redo": ("missed", "skipped", "re-clean", "unhappy", "standard"),
}


class ConceptEmbedder:
    provider = "test"
    model = "test-concepts"
    dimensions = 1024

    def __init__(self, *, fail: Exception | None = None, delay: float = 0.0) -> None:
        self.fail, self.delay = fail, delay
        self.calls: list[tuple[EmbeddingKind, int]] = []

    async def embed(self, texts: Sequence[str], kind: EmbeddingKind) -> list[list[float]]:
        self.calls.append((kind, len(texts)))
        await asyncio.sleep(self.delay)
        if self.fail:
            raise self.fail
        return [self.vector(text) for text in texts]

    def vector(self, text: str) -> list[float]:
        numbers = [0.0] * self.dimensions
        lowered = text.lower()
        for place, words in enumerate(CONCEPTS.values()):
            numbers[place] = float(sum(lowered.count(word) for word in words))
        numbers[-1] = 0.01  # never all zeros
        length = math.sqrt(sum(x * x for x in numbers))
        return [x / length for x in numbers]

    async def close(self) -> None:
        pass


@pytest.fixture
async def shop(auth: Auth) -> AsyncIterator[Shop]:
    made = await open_shop(auth)
    yield made
    await made.http.aclose()


def worker(auth: Auth, embedder: Any) -> OutboxWorker:
    resources = auth.app.state.resources
    return OutboxWorker(
        resources.database,
        auth.worker._mailer,
        ORIGIN,
        lambda: resources.model,
        Limits.from_settings(Settings()),
        embedder,
    )


async def embedded(database: Database, shop: Shop) -> tuple[int, int, set[str | None]]:
    async with database.tenant_session(UUID(shop.id)) as session:
        total, done, bits = (
            await session.execute(
                select(
                    func.count(),
                    func.count(KnowledgeChunk.embedding),
                    func.count(KnowledgeChunk.embedding_bits),
                )
            )
        ).one()
        models = set(await session.scalars(select(KnowledgeChunk.embedding_model)))
    assert done == bits  # the bits are always made from the numbers
    return total, done, models


async def test_an_upload_is_indexed_once_in_the_background(
    shop: Shop,
    auth: Auth,
    database: Database,
    owner: AsyncConnection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    concepts = ConceptEmbedder()
    monkeypatch.setattr(auth.app.state.resources, "embedder", concepts)
    document = await upload(shop, "guide.md", fixture("customer-guide.md"))
    total, done, _ = await embedded(database, shop)
    assert (done, concepts.calls) == (0, [])  # the upload doesn't wait for the provider
    work = worker(auth, concepts)
    while await work.run_once():
        pass
    total, done, models = await embedded(database, shop)
    assert done == total and models == {"test-concepts"}
    assert concepts.calls == [("document", total)]
    await work.clean_up()  # the sweep finds nothing left to do for this document
    waiting = await owner.scalar(
        text(
            "SELECT count(*) FROM outbox_events WHERE kind = 'embed_document' "
            "AND payload ->> 'document_id' = :id AND status = 'pending'"
        ),
        {"id": document["id"]},
    )
    assert waiting == 0


async def test_meaning_finds_what_words_miss(
    shop: Shop, auth: Auth, monkeypatch: pytest.MonkeyPatch
) -> None:
    concepts = ConceptEmbedder()
    guide = await upload(shop, "guide.md", fixture("customer-guide.md"))
    await upload(shop, "handbook.md", fixture("team-handbook.md"))
    question = "Is it fine if nobody is in?"
    assert not any("lockbox" in hit["text"] for hit in await found(shop, question))
    work = worker(auth, concepts)
    await work.clean_up()  # uploaded while embeddings were off: the sweep queues them
    while await work.run_once():
        pass
    monkeypatch.setattr(auth.app.state.resources, "embedder", concepts)
    hits = await found(shop, question)
    assert any("need to be home" in hit["text"] for hit in hits[:3])
    assert concepts.calls[-1] == ("query", 1)
    # A document switched off is left out of meaning search too.
    await shop.http.patch(f"knowledge/documents/{guide['id']}", json={"active": False})
    assert all(hit["document_id"] != guide["id"] for hit in await found(shop, question))


@pytest.mark.parametrize(
    "broken",
    [
        ConceptEmbedder(fail=EmbeddingError("status 503")),
        ConceptEmbedder(delay=knowledge_documents.QUERY_TIMEOUT_SECONDS + 1),
    ],
    ids=["provider down", "provider slow"],
)
async def test_words_alone_answer_when_the_provider_fails(
    shop: Shop, auth: Auth, monkeypatch: pytest.MonkeyPatch, broken: ConceptEmbedder
) -> None:
    await upload(shop, "guide.md", fixture("customer-guide.md"))
    monkeypatch.setattr(knowledge_documents, "QUERY_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(auth.app.state.resources, "embedder", broken)
    started = asyncio.get_running_loop().time()
    hits = await found(shop, "lockbox")
    assert "lockbox" in hits[0]["text"]
    assert asyncio.get_running_loop().time() - started < 1  # it didn't wait for the provider


async def test_a_failed_indexing_job_is_retried_and_carries_on(
    shop: Shop,
    auth: Auth,
    database: Database,
    owner: AsyncConnection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(knowledge_documents, "EMBED_BATCH", 2)
    concepts = ConceptEmbedder()
    monkeypatch.setattr(auth.app.state.resources, "embedder", concepts)
    await upload(shop, "guide.md", fixture("customer-guide.md"))
    total, _, _ = await embedded(database, shop)
    original = concepts.embed
    calls = 0

    async def second_call_fails(texts: Sequence[str], kind: EmbeddingKind) -> list[list[float]]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise EmbeddingError("status 500")
        return await original(texts, kind)

    monkeypatch.setattr(concepts, "embed", second_call_fails)
    work = worker(auth, concepts)
    assert await work.run_once() == 1
    _, done, _ = await embedded(database, shop)
    assert done == 2  # the first batch was kept
    await owner.execute(
        text("UPDATE outbox_events SET available_at = now() WHERE kind = 'embed_document'")
    )
    await owner.commit()
    while await work.run_once():
        pass
    _, done, _ = await embedded(database, shop)
    assert done == total


async def test_a_new_model_reindexes_and_old_numbers_are_never_mixed_in(
    shop: Shop, auth: Auth, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await upload(shop, "guide.md", fixture("customer-guide.md"))
    first = MockEmbedder()
    work = worker(auth, first)
    await work.clean_up()
    while await work.run_once():
        pass
    concepts = ConceptEmbedder()
    monkeypatch.setattr(auth.app.state.resources, "embedder", concepts)
    # Until reindexed, the new model's question finds nothing by meaning; words still answer.
    assert "lockbox" in (await found(shop, "lockbox"))[0]["text"]
    assert not any("need to be home" in h["text"] for h in await found(shop, "nobody in"))
    work = worker(auth, concepts)
    await work.clean_up()
    while await work.run_once():
        pass
    _, _, models = await embedded(database, shop)
    assert models == {"test-concepts"}
    assert "need to be home" in (await found(shop, "nobody in"))[0]["text"]


async def test_meaning_never_crosses_businesses(
    shop: Shop, auth: Auth, monkeypatch: pytest.MonkeyPatch
) -> None:
    concepts = ConceptEmbedder()
    other = await open_shop(auth)  # first: signing up runs the harness's own worker
    monkeypatch.setattr(auth.app.state.resources, "embedder", concepts)
    mine = await upload(shop, "guide.md", fixture("customer-guide.md"))
    try:
        theirs = await upload(other, "guide.md", fixture("customer-guide.md"))
        work = worker(auth, concepts)
        while await work.run_once():
            pass
        assert {h["document_id"] for h in await found(shop, "nobody in")} == {mine["id"]}
        assert {h["document_id"] for h in await found(other, "nobody in")} == {theirs["id"]}
        await other.http.delete(f"knowledge/documents/{theirs['id']}")
        assert await found(other, "nobody in") == []
    finally:
        await other.http.aclose()


def test_ranks_are_merged_fairly() -> None:
    a, b, c, d = (UUID(int=n) for n in range(1, 5))
    assert knowledge_documents.merge_ranks([[a, b, c], [c, d]]) == [c, a, b, d]
    assert knowledge_documents.merge_ranks([[a, b], []]) == [a, b]
    assert knowledge_documents.merge_ranks([[], []]) == []


def test_embeddings_are_off_unless_set_and_mocks_are_refused_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The defaults alone: neither a .env file (CI copies .env.example) nor the environment.
    for name in ("EMBEDDINGS_PROVIDER", "VOYAGE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert Settings(_env_file=None).embeddings_provider == "off"
    assert build_embedder(Settings(_env_file=None)) is None
    assert isinstance(
        build_embedder(Settings(_env_file=None, embeddings_provider="mock")), MockEmbedder
    )
    with pytest.raises(ValueError, match="VOYAGE_API_KEY"):
        Settings(_env_file=None, embeddings_provider="voyage")
    with pytest.raises(ValueError, match="embeddings"):
        Settings(
            _env_file=None,
            app_env="production",
            embeddings_provider="mock",
            llm_provider="anthropic",
            anthropic_api_key="x",
            mail_provider="resend",
            resend_api_key="x",
            mail_from="App <mail@example.com>",
            telephony_provider="twilio",
            twilio_account_sid="AC" + "0" * 32,
            twilio_auth_token="x",
            public_app_url="https://example.com",
        )


def fake_voyage(
    seen: list[httpx.Request], *, status: int = 200, dimensions: int = 1024
) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status != 200:
            return httpx.Response(status, json={"detail": "echo of the input: secret words"})
        texts = json.loads(request.content)["input"]
        data = [
            {
                "object": "embedding",
                "index": i,
                "embedding": [1.0 if j == i % dimensions else 0.0 for j in range(dimensions)],
            }
            for i in reversed(range(len(texts)))  # out of order, as an answer may be
        ]
        return httpx.Response(200, json={"object": "list", "data": data, "usage": {}})

    return httpx.MockTransport(answer)


async def test_the_voyage_adapter_sends_and_reads_as_documented() -> None:
    seen: list[httpx.Request] = []
    voyage = VoyageEmbedder("test-key", transport=fake_voyage(seen))
    vectors = await voyage.embed([f"passage {n}" for n in range(300)], "document")
    assert len(vectors) == 300 and len(seen) == 3  # batches of 128
    assert all(abs(sum(x * x for x in v) - 1) < 1e-9 for v in vectors)  # unit length
    # Kept in the order asked, not the order answered: text n points along axis n.
    assert [v.index(max(v)) for v in vectors[:3]] == [0, 1, 2]
    request = seen[0]
    assert str(request.url) == "https://api.voyageai.com/v1/embeddings"
    assert request.headers["authorization"] == "Bearer test-key"
    body = json.loads(request.content)
    assert body["model"] == "voyage-4-lite" and body["input_type"] == "document"
    assert (body["output_dimension"], body["output_dtype"]) == (1024, "float")
    await voyage.close()


@pytest.mark.parametrize(("status", "dimensions"), [(429, 1024), (500, 1024), (200, 512)], ids=str)
async def test_voyage_failures_are_reported_without_their_text(
    status: int, dimensions: int
) -> None:
    voyage = VoyageEmbedder("k", transport=fake_voyage([], status=status, dimensions=dimensions))
    with pytest.raises(EmbeddingError) as raised:
        await voyage.embed(["a question"], "query")
    assert "secret" not in str(raised.value) and "question" not in str(raised.value)
    await voyage.close()


async def test_a_job_finished_without_numbers_is_queued_again(
    shop: Shop,
    auth: Auth,
    database: Database,
    owner: AsyncConnection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    concepts = ConceptEmbedder()
    monkeypatch.setattr(auth.app.state.resources, "embedder", concepts)
    document = await upload(shop, "guide.md", fixture("customer-guide.md"))
    without = worker(auth, None)  # a worker whose settings have embeddings off
    assert await without.run_once() == 1
    row = (
        await owner.execute(
            text(
                "SELECT status, last_error FROM outbox_events "
                "WHERE kind = 'embed_document' AND payload ->> 'document_id' = :id"
            ),
            {"id": document["id"]},
        )
    ).one()
    assert tuple(row) == ("pending", "LookupError")  # refused, to be tried again; not marked done
    # As if an older worker had marked it done anyway, or it ran out of attempts.
    await owner.execute(
        text(
            "UPDATE outbox_events SET status = 'done' "
            "WHERE kind = 'embed_document' AND payload ->> 'document_id' = :id"
        ),
        {"id": document["id"]},
    )
    await owner.commit()
    work = worker(auth, concepts)
    await work.clean_up()  # the sweep sees the passages still have no numbers
    while await work.run_once():
        pass
    total, done, _ = await embedded(database, shop)
    assert done == total
