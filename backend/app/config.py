"""Application settings, loaded from environment variables."""

import base64
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.auth import totp
from app.integrations.sentry import ADDRESS

REPO_ROOT = Path(__file__).resolve().parents[2]
# The version of the terms, privacy policy and refund rules in app/legal: the day it was written.
# A new one asks everybody to agree again, and is a draft until TERMS_APPROVED names it.
TERMS_VERSION = "2026-12-29"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_env: Literal["local", "test", "staging", "production"] = "local"
    public_app_url: str = "http://localhost:5173"
    # Other addresses that reach this site, such as an earlier one, separated by commas. Their
    # pages send visitors on to the one above, and calls still set to them are answered.
    other_app_urls: str = ""

    database_url: SecretStr | None = None
    redis_url: SecretStr | None = None

    llm_provider: Literal["mock", "anthropic"] = "mock"
    mail_provider: Literal["mock", "resend"] = "mock"
    telephony_provider: Literal["mock", "twilio"] = "mock"
    # Off: document search uses words alone. Off by default, so a deploy never needs a key.
    embeddings_provider: Literal["off", "mock", "voyage"] = "off"
    voyage_api_key: SecretStr | None = None
    voyage_model: str = "voyage-4-lite"
    # Seals calendar passwords and sign-ins, QuickBooks', and the keys of people's authenticator
    # apps: 32 random bytes in base64. Without it none can be set up. Changing it disconnects every
    # calendar and QuickBooks company, and leaves people with two-step sign-in their recovery codes.
    calendar_credentials_key: SecretStr | None = None
    # A labelled practice calendar, for trying sync without an account. Refused in production.
    calendar_mock: bool = False
    # Free app registrations; without them, the Google or Outlook button says it isn't set up.
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    microsoft_client_id: str | None = None
    microsoft_client_secret: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    resend_api_key: SecretStr | None = None
    # For notices of bounced and unwanted newsletters. Without it nobody is told of either.
    resend_webhook_secret: SecretStr | None = None
    llm_model_chat: str = "claude-opus-5-5"
    llm_effort_chat: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    # Per UTC day. Checked before every call to a paid model.
    llm_daily_spend_limit_usd: Decimal = Field(default=Decimal(5), gt=0)
    llm_tenant_daily_spend_limit_usd: Decimal = Field(default=Decimal(1), gt=0)
    mail_from: str | None = None
    # Twilio signs its requests with the account's auth token, so checking them needs it.
    twilio_account_sid: str | None = None
    twilio_auth_token: SecretStr | None = None
    # Optional, for managing numbers: a restricted API key, preferred over the auth token.
    twilio_api_key_sid: str | None = None
    twilio_api_key_secret: SecretStr | None = None
    # Phone numbers the app may buy for paying businesses, for the whole site. Each costs the site
    # money every month. 0: owners can't pick one, and the operator connects them.
    phone_number_limit: int = Field(default=0, ge=0, le=1000)
    # What Twilio plays to callers of a bought number when this site is down.
    twilio_fallback_url: str | None = None

    # Calls to customers. Off until the owner of the site has had the safeguards checked by counsel.
    outbound_calls: bool = False

    # Refuses new passwords found in known data breaches. Sends Have I Been Pwned the first 5
    # characters of a password's SHA-1, never the password.
    breached_password_check: bool = False

    # The site's operator: the one account that may open the admin page, and the key its
    # authenticator app makes codes from. Without both there is no admin page.
    platform_admin_email: str | None = None
    platform_admin_code_key: SecretStr | None = None

    # Payments. Off: nobody can subscribe, and every business works without a plan.
    billing_provider: Literal["off", "mock", "stripe"] = "off"
    stripe_secret_key: SecretStr | None = None
    stripe_webhook_secret: SecretStr | None = None
    # For notices about businesses' own accounts. Without it their customers can't pay online.
    stripe_connect_webhook_secret: SecretStr | None = None
    # Must be turned on together with a live key, so real money is never taken by accident.
    stripe_live: bool = False

    # QuickBooks. sandbox: Intuit's practice companies, with the app's development keys. live: real
    # books, with its production keys. mock: a labelled pretend one, refused in production.
    quickbooks_mode: Literal["off", "mock", "sandbox", "live"] = "off"
    quickbooks_client_id: str | None = None
    quickbooks_client_secret: SecretStr | None = None
    # Where owners add this site's Zapier app to their own account: its invite link, or its page in
    # Zapier's directory. Without it Zapier can't be connected.
    zapier_app_url: str | None = None

    # Fault switches, for proving a caller can still leave a message. Refused in production.
    fault_claude_off: bool = False  # every request to the model fails at once
    fault_relay_off: bool = False  # the live conversation's connection is refused

    # Where faults are reported (Sentry). Without it they are only written to the log.
    sentry_dsn: SecretStr | None = None

    # Convenient locally. Deployed environments run `python -m app.workers` separately.
    worker_in_api: bool = False
    dev_outbox_dir: Path = REPO_ROOT / "var" / "dev-outbox"

    # What visitors see the product called: page titles, the home page and the menu.
    product_name: str = Field(default="Executive Assistant", min_length=1, max_length=60)

    # Who runs the site: shown to everyone on its contact, terms, privacy and refund pages and at
    # the end of its own emails. The email address is where people write for help.
    operator_name: str | None = Field(default=None, max_length=200)
    operator_address: str | None = Field(default=None, max_length=300)
    contact_email: str | None = None
    # The TERMS_VERSION a lawyer has approved. Any other version is shown as a draft.
    terms_approved: str | None = None

    # Set in the deployed image: the built frontend, served from the same origin.
    web_dir: Path | None = None
    # The header in which the hosting proxy reports the visitor's address. Set it only where that
    # proxy overwrites whatever the visitor sent; otherwise request limits can be dodged.
    client_ip_header: str | None = None

    @property
    def origin(self) -> str:
        return self.public_app_url.rstrip("/")

    @property
    def other_origins(self) -> tuple[str, ...]:
        given = (url.strip().rstrip("/") for url in self.other_app_urls.split(","))
        return tuple(url for url in given if url and url != self.origin)

    @property
    def terms_are_draft(self) -> bool:
        return self.terms_approved != TERMS_VERSION

    @property
    def secure_cookies(self) -> bool:
        return self.public_app_url.startswith("https://")

    @property
    def dev_outbox_enabled(self) -> bool:
        """It shows sign-in links, so it exists only on a developer's machine."""
        return self.mail_provider == "mock" and self.app_env in ("local", "test")

    @property
    def mocked_providers(self) -> list[str]:
        providers = {
            "llm": self.llm_provider,
            "mail": self.mail_provider,
            "telephony": self.telephony_provider,
            "embeddings": self.embeddings_provider,
            "calendar": "mock" if self.calendar_mock else "real",
            "billing": self.billing_provider,
            "quickbooks": self.quickbooks_mode,
        }
        return [name for name, value in providers.items() if value == "mock"]

    @property
    def faults(self) -> list[str]:
        switches = {"claude_off": self.fault_claude_off, "relay_off": self.fault_relay_off}
        return [name for name, on in switches.items() if on]

    @model_validator(mode="after")
    def check_configuration(self) -> Self:
        problems: list[str] = []
        if self.llm_provider == "anthropic" and not self.anthropic_api_key:
            problems.append("LLM_PROVIDER=anthropic requires ANTHROPIC_API_KEY")
        if self.mail_provider == "resend" and not self.resend_api_key:
            problems.append("MAIL_PROVIDER=resend requires RESEND_API_KEY")
        if self.mail_provider == "resend" and not self.mail_from:
            problems.append("MAIL_PROVIDER=resend requires MAIL_FROM")
        webhook = self.resend_webhook_secret
        if webhook and not webhook.get_secret_value().startswith("whsec_"):
            problems.append("RESEND_WEBHOOK_SECRET must start with whsec_")
        if self.sentry_dsn and not ADDRESS.fullmatch(self.sentry_dsn.get_secret_value()):
            problems.append("SENTRY_DSN must look like https://<key>@<host>/<number>")
        if self.embeddings_provider == "voyage" and not self.voyage_api_key:
            problems.append("EMBEDDINGS_PROVIDER=voyage requires VOYAGE_API_KEY")
        if self.billing_provider == "stripe":
            problems += self._stripe_problems()
        if self.calendar_credentials_key and not _is_key(
            self.calendar_credentials_key.get_secret_value()
        ):
            problems.append("CALENDAR_CREDENTIALS_KEY must be 32 random bytes in base64")
        if bool(self.platform_admin_email) != bool(self.platform_admin_code_key):
            problems.append("PLATFORM_ADMIN_EMAIL and PLATFORM_ADMIN_CODE_KEY go together")
        if self.platform_admin_code_key:
            try:
                totp.decode_key(self.platform_admin_code_key.get_secret_value())
            except ValueError:
                problems.append("PLATFORM_ADMIN_CODE_KEY must be a base32 key")
        if self.contact_email and not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", self.contact_email):
            problems.append("CONTACT_EMAIL must be one email address")
        if bool(self.google_client_id) != bool(self.google_client_secret):
            problems.append("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET go together")
        if bool(self.microsoft_client_id) != bool(self.microsoft_client_secret):
            problems.append("MICROSOFT_CLIENT_ID and MICROSOFT_CLIENT_SECRET go together")
        if self.quickbooks_mode in ("sandbox", "live") and not (
            self.quickbooks_client_id and self.quickbooks_client_secret
        ):
            problems.append(
                f"QUICKBOOKS_MODE={self.quickbooks_mode} requires QUICKBOOKS_CLIENT_ID and "
                "QUICKBOOKS_CLIENT_SECRET"
            )
        if self.quickbooks_mode != "off" and not self.calendar_credentials_key:
            problems.append("QUICKBOOKS_MODE requires CALENDAR_CREDENTIALS_KEY")
        if self.zapier_app_url and not re.fullmatch(
            r"https://zapier\.com/[\w./?=&%-]+", self.zapier_app_url
        ):
            problems.append("ZAPIER_APP_URL must start with https://zapier.com/")
        if self.telephony_provider == "twilio" and not (
            self.twilio_account_sid and self.twilio_auth_token
        ):
            problems.append(
                "TELEPHONY_PROVIDER=twilio requires TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN"
            )
        if self.twilio_fallback_url and not self.twilio_fallback_url.startswith("https://"):
            problems.append("TWILIO_FALLBACK_URL must use https")
        if self.app_env == "production":
            if self.mocked_providers:
                problems.append(f"mocks are refused in production: {self.mocked_providers}")
            if self.faults:
                problems.append(f"fault switches are refused in production: {self.faults}")
            if not (self.operator_name and self.operator_address and self.contact_email):
                problems.append("OPERATOR_NAME, OPERATOR_ADDRESS and CONTACT_EMAIL are required")
            if not self.client_ip_header:
                # Every visitor would seem to be the proxy, and share one limit on sign-ins.
                problems.append("CLIENT_IP_HEADER is required")
            if self.terms_are_draft:
                problems.append(
                    f"draft terms are refused in production: once a lawyer has approved version "
                    f"{TERMS_VERSION}, set TERMS_APPROVED to it"
                )
        if self.app_env in ("staging", "production"):
            # Session cookies are only marked Secure over https.
            if not self.public_app_url.startswith("https://"):
                problems.append("PUBLIC_APP_URL must use https")
            if not all(re.fullmatch(r"https://[a-z0-9.-]+", url) for url in self.other_origins):
                problems.append("OTHER_APP_URLS must be https addresses separated by commas")
            if not self.database_url:
                problems.append("DATABASE_URL is required")
            if not self.redis_url:
                problems.append("REDIS_URL is required")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _stripe_problems(self) -> list[str]:
        if not (self.stripe_secret_key and self.stripe_webhook_secret):
            return ["BILLING_PROVIDER=stripe requires STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET"]
        problems = []
        kind = "live" if self.stripe_live else "test"
        if not self.stripe_secret_key.get_secret_value().startswith((f"sk_{kind}_", f"rk_{kind}_")):
            problems.append(
                f"STRIPE_SECRET_KEY must be a {kind} key: STRIPE_LIVE is {self.stripe_live}"
            )
        if not self.stripe_webhook_secret.get_secret_value().startswith("whsec_"):
            problems.append("STRIPE_WEBHOOK_SECRET must start with whsec_")
        connect = self.stripe_connect_webhook_secret
        if connect and not connect.get_secret_value().startswith("whsec_"):
            problems.append("STRIPE_CONNECT_WEBHOOK_SECRET must start with whsec_")
        return problems


def _is_key(text: str) -> bool:
    try:
        return len(base64.urlsafe_b64decode(text.strip() + "=" * (-len(text.strip()) % 4))) == 32
    except ValueError:
        return False


class MigrationSettings(BaseSettings):
    """Owner credentials. Separate so that the running application never loads them."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", extra="ignore", hide_input_in_errors=True
    )

    migration_database_url: SecretStr


@lru_cache
def get_settings() -> Settings:
    return Settings()
