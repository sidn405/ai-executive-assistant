from typing import Any

import pytest
from pydantic import ValidationError

from app.config import Settings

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
}


def test_complete_production_settings_are_accepted() -> None:
    assert Settings(**PRODUCTION).mocked_providers == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"llm_provider": "mock"}, "mocks are refused"),
        ({"mail_provider": "mock"}, "mocks are refused"),
        ({"public_app_url": "http://app.example.com"}, "https"),
        ({"database_url": None}, "DATABASE_URL"),
        ({"redis_url": None}, "REDIS_URL"),
        ({"anthropic_api_key": None}, "ANTHROPIC_API_KEY"),
        ({"resend_api_key": None}, "RESEND_API_KEY"),
        ({"mail_from": None}, "MAIL_FROM"),
        ({"telephony_provider": "mock"}, "mocks are refused"),
        ({"twilio_auth_token": None}, "TWILIO_AUTH_TOKEN"),
        ({"twilio_account_sid": None}, "TWILIO_ACCOUNT_SID"),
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
