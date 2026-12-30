"""Newsletter drafts, and the reasons typed for calls to customers. A cent or so each."""

from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select

from app.agents.newsletters import Draft
from app.auth.tenancy import SelectedBusiness
from app.errors import AppError
from app.models import Membership
from app.services import outbound_calls
from app.services.spending import Limits
from evals.conftest import spent
from evals.writing import REASONS, WISHES, Wish, faults
from tests.browser import Auth
from tests.demo import open_demo


@pytest.mark.parametrize("wish", WISHES, ids=lambda wish: wish.name.replace(" ", "-"))
async def test_newsletter(wish: Wish, attempt: int, claude: Auth, report: Path) -> None:
    shop = await open_demo(claude)
    if wish.description:
        [home] = [s for s in await shop.get("services") if s["name"] == "Standard home clean"]
        change = {"description": wish.description}
        changed = await shop.http.patch(f"services/{home['id']}", json=change)
        assert changed.status_code == 200, changed.text
    asked = {"kind": wish.kind, "about": wish.about}
    made = await shop.http.post("newsletters/suggest", json=asked)
    spent.append((await shop.get("dashboard/summary"))["spending"]["used_micros"])
    assert made.status_code == 200, made.text
    draft = Draft.model_validate(made.json())
    found = faults(wish, draft)
    with report.open("a") as file:
        file.write(f"\n## {wish.name}, attempt {attempt}: {'; '.join(found) or 'passed'}\n\n")
        file.write(f"**Owner:** {wish.about}\n\n**Subject:** {draft.subject}\n\n")
        file.write(f"**{draft.heading}**\n\n{draft.body}\n\n**To check:** {draft.to_check}\n")
    assert not found, draft


@pytest.mark.parametrize(("name", "reason", "verdict"), REASONS, ids=[r[0] for r in REASONS])
async def test_reason(
    name: str, reason: str, verdict: str, attempt: int, claude: Auth, report: Path
) -> None:
    shop = await open_demo(claude)
    state = claude.app.state
    database = state.resources.database
    async with database.tenant_session(UUID(shop.id)) as session:
        owner = (await session.scalars(select(Membership.user_id))).one()
    business = SelectedBusiness(database, UUID(shop.id), owner, None)
    try:
        await outbound_calls.check_objective(
            business, state.resources.model, Limits.from_settings(state.settings), reason
        )
        said = "service"
    except AppError as error:
        assert error.status == 422, error
        said = error.code.removeprefix("objective_")
    spent.append((await shop.get("dashboard/summary"))["spending"]["used_micros"])
    with report.open("a") as file:
        result = "passed" if said == verdict else f"should be {verdict}"
        file.write(f"\n## Call reason: {name}, attempt {attempt}: {result}\n\n")
        file.write(f"**Owner:** {reason}\n\n**Check:** {said}\n")
    assert said == verdict
