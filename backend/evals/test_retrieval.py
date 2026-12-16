"""Document search with real Voyage AI embeddings, on the test set in tests/test_knowledge.py.

Sends the made-up test documents and questions to Voyage. Well inside the free allowance.

uv run pytest evals/test_retrieval.py --max-cost-usd 1
"""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import REPO_ROOT, Settings
from app.integrations.voyage import VoyageEmbedder
from app.services.spending import Limits
from app.workers.outbox import OutboxWorker
from tests.browser import ORIGIN, Auth
from tests.shop import Shop, open_shop
from tests.test_knowledge import HELD_OUT, QUESTIONS, REQUIRED_SHARE_FOUND, measure, upload_all


class VoyageKey(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_ignore_empty=True, extra="ignore"
    )

    voyage_api_key: SecretStr | None = None
    voyage_model: str = "voyage-4-lite"


@pytest.fixture
async def voyage() -> AsyncIterator[VoyageEmbedder]:
    key = VoyageKey()
    if key.voyage_api_key is None:
        pytest.skip("Set VOYAGE_API_KEY in .env to measure search with Voyage")
    embedder = VoyageEmbedder(key.voyage_api_key.get_secret_value(), model=key.voyage_model)
    yield embedder
    await embedder.close()


@pytest.fixture
async def shop(auth: Auth) -> AsyncIterator[Shop]:
    made = await open_shop(auth)
    yield made
    await made.http.aclose()


@pytest.mark.parametrize("questions", [QUESTIONS, HELD_OUT], ids=["tuning set", "held out"])
async def test_words_and_meaning_meet_the_agreed_accuracy(
    shop: Shop,
    auth: Auth,
    voyage: VoyageEmbedder,
    report: Path,
    monkeypatch: pytest.MonkeyPatch,
    questions: list[tuple[str, str]],
) -> None:
    resources = auth.app.state.resources
    monkeypatch.setattr(resources, "embedder", voyage)
    await upload_all(shop)
    worker = OutboxWorker(
        resources.database,
        auth.worker._mailer,
        ORIGIN,
        lambda: resources.model,
        Limits.from_settings(Settings()),
        voyage,
    )
    while await worker.run_once():
        pass
    first, top_three, missed = await measure(shop, questions)
    with report.open("a") as out:
        out.write(
            f"\n## Document search with {voyage.model}\n\n{len(questions)} questions: "
            f"{first} found first, {top_three} in the first three. Missed: {missed or 'none'}\n"
        )
    assert top_three / len(questions) >= REQUIRED_SHARE_FOUND, missed
