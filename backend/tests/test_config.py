from typing import Any

import pytest
from pydantic import ValidationError

from app.config import TERMS_VERSION, Settings

PRODUCTION: dict[str, Any] = {
    "_env_file": None,
    "app_env": "production",
    "public_app_url": "https://app.example.com",
    "database_url": "postgresql+asyncpg://u:p@db/x",
    "redis_url": "redis://cache",
    "llm_provider": "anthropic",
    "anthropic_api_key": "test-key",
    "mail_provider": "resend",
    "resend_api_key": "test-key",
    "mail_from": "Example <hello@example.com>",
    "telephony_provider": "twilio",
    "twilio_account_sid": "AC" + "1" * 32,
    "twilio_auth_token": "test-token",
    "operator_name": "Example Company",
    "operator_address": "1 Example Street, Springfield",
    "contact_email": "help@example.com",
    "terms_approved": TERMS_VERSION,
    "client_ip_header": "X-Real-IP",
}

STRIPE: dict[str, Any] = {
    "billing_provider": "stripe",
    "stripe_secret_key": "sk_" + "test_x",
    "stripe_webhook_secret": "whsec_" + "x",
}


def test_complete_production_settings_are_accepted() -> None:
    assert Settings(**PRODUCTION).mocked_providers == []
    assert Settings(**(PRODUCTION | STRIPE)).mocked_providers == []
    live = STRIPE | {"stripe_secret_key": "rk_" + "live_x", "stripe_live": True}
    assert Settings(**(PRODUCTION | live)).stripe_live


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"llm_provider": "mock"}, "mocks are refused"),
        ({"client_ip_header": None}, "CLIENT_IP_HEADER is required"),
        ({"mail_provider": "mock"}, "mocks are refused"),
        ({"public_app_url": "http://app.example.com"}, "https"),
        ({"other_app_urls": "https://old.example.com, http://b.example.com"}, "OTHER_APP_URLS"),
        ({"other_app_urls": "old.example.com"}, "OTHER_APP_URLS"),
        ({"other_app_urls": "https://old.example.com/login"}, "OTHER_APP_URLS"),
        ({"database_url": None}, "DATABASE_URL"),
        ({"redis_url": None}, "REDIS_URL"),
        ({"anthropic_api_key": None}, "ANTHROPIC_API_KEY"),
        ({"resend_api_key": None}, "RESEND_API_KEY"),
        ({"mail_from": None}, "MAIL_FROM"),
        ({"telephony_provider": "mock"}, "mocks are refused"),
        ({"terms_approved": None}, "draft terms"),
        ({"terms_approved": "2026-01-01"}, "draft terms"),
        ({"operator_name": None}, "OPERATOR_NAME"),
        ({"operator_address": None}, "OPERATOR_ADDRESS"),
        ({"contact_email": None}, "CONTACT_EMAIL"),
        ({"contact_email": "Help <a@example.com>"}, "one email address"),
        ({"twilio_auth_token": None}, "TWILIO_AUTH_TOKEN"),
        ({"twilio_account_sid": None}, "TWILIO_ACCOUNT_SID"),
        ({"billing_provider": "mock"}, "mocks are refused"),
        ({"billing_provider": "stripe"}, "STRIPE_SECRET_KEY"),
        (STRIPE | {"stripe_webhook_secret": None}, "STRIPE_WEBHOOK_SECRET"),
        (STRIPE | {"stripe_webhook_secret": "other"}, "must start with whsec_"),
        (STRIPE | {"stripe_connect_webhook_secret": "other"}, "CONNECT_WEBHOOK_SECRET must start"),
        # Real money needs both the live key and the switch.
        (STRIPE | {"stripe_secret_key": "sk_" + "live_x"}, "must be a test key"),
        (STRIPE | {"stripe_live": True}, "must be a live key"),
    ],
)
def test_unsafe_production_settings_are_refused(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(**(PRODUCTION | change))


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_development_outbox_is_never_deployed(app_env: str) -> None:
    assert not Settings(**(PRODUCTION | {"app_env": app_env})).dev_outbox_enabled
    staging = PRODUCTION | {"app_env": "staging", "mail_provider": "mock"}
    assert not Settings(**staging).dev_outbox_enabled


def test_secrets_are_not_shown() -> None:
    settings = Settings(**(PRODUCTION | {"anthropic_api_key": "very-secret-value"}))
    assert "very-secret-value" not in repr(settings)


def test_secrets_are_not_shown_in_configuration_errors() -> None:
    values = PRODUCTION | {"anthropic_api_key": "very-secret-value", "redis_url": None}
    with pytest.raises(ValidationError) as caught:
        Settings(**values)
    assert "very-secret-value" not in str(caught.value)


@pytest.mark.parametrize("switch", ["fault_claude_off", "fault_relay_off"])
def test_fault_switches_are_refused_in_production(switch: str) -> None:
    with pytest.raises(ValidationError, match="fault switches are refused in production"):
        Settings(**(PRODUCTION | {switch: True}))
    assert Settings(**(PRODUCTION | {"app_env": "staging", switch: True})).faults
