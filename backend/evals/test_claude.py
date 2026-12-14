"""Steps 3 to 6 of the acceptance script, and a few more, against the real Claude API."""

from decimal import Decimal
from pathlib import Path

import pytest

from app.integrations.anthropic.model import ClaudeModel
from evals.cases import CASES, Case, problems
from evals.conftest import Key, spent
from tests.browser import Auth
from tests.chat import ask, new_chat
from tests.demo import open_demo


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name.replace(" ", "-"))
async def test_claude(
    case: Case, attempt: int, auth: Auth, report: Path, request: pytest.FixtureRequest
) -> None:
    limit = Decimal(request.config.getoption("--max-cost-usd"))
    settings = auth.app.state.settings = auth.app.state.settings.model_copy(
        # The platform's total covers the whole run, because the database starts empty.
        update={"llm_daily_spend_limit_usd": limit, "llm_tenant_daily_spend_limit_usd": limit}
    )
    key = Key().anthropic_api_key
    auth.app.state.resources.model = ClaudeModel.connect(
        key.get_secret_value() if key else None,
        model=settings.llm_model_chat,
        effort=settings.llm_effort_chat,
    )
    shop = await open_demo(auth)
    if case.prepare:
        await case.prepare(shop)

    reply = await ask(shop, chat := await new_chat(shop), case.question)
    spent.append((await shop.get("dashboard/summary"))["spending"]["used_micros"])
    if reply.error:
        pytest.fail(f"No reply: {reply.error}. Check the key or sign-in, the credit and the limit.")
    said = (await shop.get(f"conversations/{chat}/messages"))[-1]["text"]
    found = problems(case, said)
    with report.open("a") as file:
        verdict = "; ".join(found) or "passed"
        file.write(f"\n## {case.name}, attempt {attempt}: {verdict}\n\n")
        file.write(f"**Customer:** {case.question}\n\n**Assistant:** {said}\n")
    assert not found, said
