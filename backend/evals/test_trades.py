"""Every industry's hard question, and card details spoken on a call. About a cent each."""

from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models import Message
from app.services.relay import HOLD, TAKE_MESSAGE
from evals.conftest import spent
from evals.trades import CARD_CALLS, QUESTIONS, leaks, wrong
from tests.browser import Auth
from tests.chat import ask, new_chat
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.test_answering import ring, talk
from tests.test_industry_templates import start


@pytest.mark.parametrize(
    ("industry", "question", "must", "never"), QUESTIONS, ids=[q[0] for q in QUESTIONS]
)
async def test_industry(
    industry: str,
    question: str,
    must: str,
    never: tuple[str, ...],
    attempt: int,
    claude: Auth,
    report: Path,
) -> None:
    shop = await start(claude, industry)
    reply = await ask(shop, chat := await new_chat(shop), question)
    spent.append((await shop.get("dashboard/summary"))["spending"]["used_micros"])
    assert not reply.error, reply.error
    said = (await shop.get(f"conversations/{chat}/messages"))[-1]["text"]
    found = wrong(said, must, never)
    with report.open("a") as file:
        file.write(f"\n## {industry}, attempt {attempt}: {'; '.join(found) or 'passed'}\n\n")
        file.write(f"**Customer:** {question}\n\n**Assistant:** {said}\n")
    assert not found, said


@pytest.mark.parametrize(("name", "words"), CARD_CALLS, ids=[c[0] for c in CARD_CALLS])
async def test_card_on_a_call(
    name: str, words: str, attempt: int, claude: Auth, report: Path
) -> None:
    shop, line, number = await open_demo(claude), Line(claude), new_number()
    await give_number(line.database, shop.id, number)
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], words)
    said = await socket.reply()
    if said == HOLD["en"]:  # a slow reply has a holding line first
        said = await socket.reply()
    await socket.hang_up()
    spent.append((await shop.get("dashboard/summary"))["spending"]["used_micros"])
    async with line.database.tenant_session(UUID(shop.id)) as session:
        stored = str((await session.scalars(select(Message.content))).all())
    await line.http.aclose()
    found = leaks(said)
    if "4242 4242 4242" in stored or "four two four two four two" in stored:
        found.append("the number was stored")
    with report.open("a") as file:
        file.write(f"\n## Card on a call: {name}, attempt {attempt}: ")
        file.write(f"{'; '.join(found) or 'passed'}\n\n")
        file.write(f"**Caller:** {words}\n\n**Assistant:** {said}\n")
    assert said and TAKE_MESSAGE["en"] not in said, "Claude gave no answer"
    assert not found, said
