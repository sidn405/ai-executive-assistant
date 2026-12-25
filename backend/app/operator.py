"""Commands for the site's operator. Each change is audited in the business's log.

    python -m app.operator connect-number --business ID --number +13125550100 \\
        --reason "Bought for this business" [--fallback-url https://handler.twilio.com/...]
    python -m app.operator move-number --business ID --number +13125550100 --reason "..."
    python -m app.operator release-number --business ID --number +13125550100 --reason "..."

    python -m app.operator set-plan --business ID --plan professional --reason "..."

    python -m app.operator admin-key

The last makes the key for the admin page's codes. It changes and stores nothing.
`--plan none` takes the plan away. The business ID is on the dashboard, under Settings > Calls.
"""

import argparse
import asyncio
import sys
from uuid import UUID

from app.auth import totp
from app.config import get_settings
from app.database import Database
from app.dependencies import build_calls
from app.errors import AppError
from app.services import numbers, plans


async def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.operator")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("connect-number", "move-number", "release-number"):
        command = commands.add_parser(name)
        command.add_argument("--business", type=UUID, required=True)
        command.add_argument("--number", required=True)
        command.add_argument("--reason", required=True)
        if name == "connect-number":
            command.add_argument("--fallback-url")
            command.add_argument("--label")
    command = commands.add_parser("set-plan")
    command.add_argument("--business", type=UUID, required=True)
    command.add_argument("--plan", required=True)
    command.add_argument("--reason", required=True)
    commands.add_parser("admin-key")
    given = parser.parse_args(arguments)
    if given.command == "admin-key":
        code_key = totp.new_key()
        print(f"PLATFORM_ADMIN_CODE_KEY: {code_key}")
        print(f"For the authenticator app: {totp.setup_link(code_key, 'operator')}")
        print("Keep it secret. Anyone with it can make the admin page's codes.")
        return 0
    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 2
    database = Database(settings.database_url.get_secret_value())
    try:
        if given.command == "set-plan":
            key = None if given.plan == "none" else given.plan
            await plans.set_plan(
                database, tenant_id=given.business, plan_key=key, reason=given.reason
            )
            print(f"Done. The business's plan is now: {given.plan}.")
        elif given.command == "connect-number":
            sid = await numbers.connect(
                database,
                build_calls(settings),
                tenant_id=given.business,
                e164=given.number,
                reason=given.reason,
                origin=settings.origin,
                fallback_url=given.fallback_url,
                label=given.label,
            )
            mock = " (MOCK: nothing was changed at Twilio)" if sid.startswith("PN-MOCK") else ""
            print(f"Connected. Calls now go to {settings.origin}{numbers.VOICE_PATH}{mock}")
        elif given.command == "move-number":
            sid = await numbers.move(
                database,
                build_calls(settings),
                tenant_id=given.business,
                e164=given.number,
                reason=given.reason,
                origin=settings.origin,
            )
            mock = " (MOCK: nothing was changed at Twilio)" if sid.startswith("PN-MOCK") else ""
            print(f"Moved. Calls now go to {settings.origin}{numbers.VOICE_PATH}{mock}")
        else:
            await numbers.release(
                database, tenant_id=given.business, e164=given.number, reason=given.reason
            )
            print("Released. The number no longer rings this business.")
    except AppError as error:
        print(error.detail, file=sys.stderr)
        return 1
    finally:
        await database.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
