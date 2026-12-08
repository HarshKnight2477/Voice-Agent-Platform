from __future__ import annotations

import json

import pytest
import structlog
from pydantic import SecretStr, ValidationError

from voice_platform.shared.config import Environment, Settings
from voice_platform.shared.logging import configure_logging, get_logger


def test_secret_is_not_exposed_in_repr(settings: Settings) -> None:
    assert "test-secret" not in repr(settings)
    assert settings.app_secret_key.get_secret_value() == "test-secret"


def test_short_secret_rejected_in_production(settings: Settings) -> None:
    with pytest.raises(ValidationError, match="APP_SECRET_KEY"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env=Environment.PRODUCTION,
            database_url=settings.database_url,
            redis_url=settings.redis_url,
            app_secret_key=SecretStr("short"),
        )


def test_missing_database_url_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, redis_url="redis://x", app_secret_key="k")  # type: ignore[call-arg, arg-type]


def test_logs_are_json_and_mask_sensitive_keys(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", json_output=True, cache_loggers=False)
    try:
        get_logger("t").info("login.attempt", password="hunter2", api_key="k123", user="u1")
    finally:
        output = capsys.readouterr().out
        structlog.reset_defaults()
    line = json.loads(output.strip().splitlines()[-1])
    assert line["event"] == "login.attempt"
    assert line["password"] == "***"
    assert line["api_key"] == "***"
    assert line["user"] == "u1"


def _hosted(settings: Settings, **over: object) -> Settings:
    values: dict[str, object] = {
        "app_env": Environment.PRODUCTION,
        "database_url": settings.database_url,
        "redis_url": settings.redis_url,
        "app_secret_key": SecretStr("x" * 40),
        "credentials_master_key": SecretStr("k"),
        "public_app_url": "https://app.example.com",
        "livekit_url": "http://livekit:7880",
        "livekit_public_url": "wss://livekit.example.com",
        "livekit_api_key": "prodkey",
        "livekit_api_secret": SecretStr("s" * 40),
        "email_provider": "smtp",
        "smtp_host": "smtp.example.com",
        "smtp_from": "Voice <no-reply@example.com>",
        "llm_provider": "anthropic",
        "anthropic_api_key": SecretStr("key"),
        "embedding_provider": "ollama",
        "operator_email": "operator@example.com",
        **over,
    }
    return Settings(_env_file=None, **values)  # type: ignore[call-arg, arg-type]


def test_hosted_settings_accept_a_complete_production_setup(settings: Settings) -> None:
    s = _hosted(settings)
    assert s.browser_livekit_url == "wss://livekit.example.com"


@pytest.mark.parametrize(
    ("over", "problem"),
    [
        ({"public_app_url": "http://app.example.com"}, "PUBLIC_APP_URL"),
        ({"livekit_public_url": "", "livekit_url": "ws://livekit:7880"}, "LIVEKIT_PUBLIC_URL"),
        ({"livekit_api_secret": SecretStr("secret")}, "LIVEKIT_API_SECRET"),
        ({"email_provider": "console"}, "EMAIL_PROVIDER"),
        ({"smtp_host": ""}, "EMAIL_PROVIDER"),
        ({"operator_email": ""}, "OPERATOR_EMAIL"),
        ({"anthropic_api_key": None}, "ANTHROPIC_API_KEY"),
        ({"embedding_provider": "hashing"}, "EMBEDDING_PROVIDER"),
    ],
)
def test_hosted_settings_refuse_local_only_values(
    settings: Settings, over: dict[str, object], problem: str
) -> None:
    with pytest.raises(ValidationError, match=problem):
        _hosted(settings, **over)


def test_browser_livekit_url_defaults_to_the_server_one(settings: Settings) -> None:
    assert settings.browser_livekit_url == settings.livekit_url
