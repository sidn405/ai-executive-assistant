"""The built application against an empty test database, for the browser tests.

Run by Playwright as: uv run python -m tests.serve. It erases the test database first, so don't run
it together with pytest. Nothing leaves this computer: Claude, email and
payments are the labelled mocks.
"""

import os
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from alembic import command

from app.auth.sealed import new_key
from app.config import REPO_ROOT, Settings
from app.main import create_app
from tests.database import TestDatabaseSettings, alembic_config, only_test_database

# So that a browser test can say, as Resend would, that an email bounced. Not a real secret.
MAIL_SECRET = "whsec_" + b64encode(b"only for browser tests").decode()


def main() -> None:
    port = int(os.environ["PORT"])
    databases = TestDatabaseSettings()
    config = alembic_config(databases.owner_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    with TemporaryDirectory() as outbox:
        app = create_app(
            # Every provider is named, so a key in a developer's .env is never used.
            Settings(
                _env_file=None,
                app_env="test",
                public_app_url=f"http://127.0.0.1:{port}",
                database_url=only_test_database(databases.app_url),
                redis_url=databases.redis_url,
                llm_provider="mock",
                mail_provider="mock",
                billing_provider="mock",
                quickbooks_mode="mock",
                outbound_calls=True,
                phone_number_limit=1000,
                calendar_credentials_key=new_key(),
                zapier_app_url="https://zapier.com/developer/public-invite/example/",
                resend_webhook_secret=MAIL_SECRET,
                operator_name="Example Company",
                operator_address="1 Example Street, Springfield",
                contact_email="help@example.com",
                worker_in_api=True,
                dev_outbox_dir=Path(outbox),
                web_dir=REPO_ROOT / "frontend" / "dist",
                # Each test names its own address, so that runs don't share request limits.
                client_ip_header="X-Test-IP",
            )
        )
        uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)


if __name__ == "__main__":
    main()
