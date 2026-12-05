from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any, ClassVar

import pytest
from pydantic import SecretStr

from voice_platform.identity import email as email_module
from voice_platform.identity.email import (
    AccountEmail,
    LocalDevEmailSender,
    SmtpEmailSender,
    build_email_sender,
)
from voice_platform.shared.config import Settings


class FakeSMTP:
    sent: ClassVar[list[EmailMessage]] = []
    calls: ClassVar[list[str]] = []
    fail: ClassVar[bool] = False

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.calls.append(f"connect {host}:{port}")

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def starttls(self, context: Any) -> None:
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login {user}")

    def send_message(self, mail: EmailMessage) -> None:
        if self.fail:
            raise smtplib.SMTPServerDisconnected("gone")
        self.sent.append(mail)


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSMTP]:
    FakeSMTP.sent, FakeSMTP.calls, FakeSMTP.fail = [], [], False
    monkeypatch.setattr(email_module.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


def _smtp_settings(settings: Settings, **over: object) -> Settings:
    values = {
        "email_provider": "smtp",
        "smtp_host": "mail.example.com",
        "smtp_port": 2525,
        "smtp_username": "platform",
        "smtp_password": SecretStr("pw"),
        "smtp_from": "Voice <no-reply@example.com>",
        **over,
    }
    return settings.model_copy(update=values)


async def test_account_email_goes_through_smtp_with_the_link(
    settings: Settings, smtp: type[FakeSMTP]
) -> None:
    sender = build_email_sender(_smtp_settings(settings))
    assert isinstance(sender, SmtpEmailSender)
    await sender.send(AccountEmail("owner@example.com", "reset_password", "https://x/r?t=abc"))
    assert smtp.calls == ["connect mail.example.com:2525", "starttls", "login platform"]
    mail = smtp.sent[0]
    assert mail["To"] == "owner@example.com" and mail["Subject"] == "Reset your password"
    assert "https://x/r?t=abc" in mail.get_content()


async def test_a_failed_send_is_logged_not_raised(
    settings: Settings, smtp: type[FakeSMTP], capsys: pytest.CaptureFixture[str]
) -> None:
    smtp.fail = True
    sender = build_email_sender(_smtp_settings(settings, smtp_username="", smtp_starttls=False))
    await sender.send(AccountEmail("a@example.com", "verify_email", "https://x/v?t=secret-token"))
    assert smtp.calls == ["connect mail.example.com:2525"]  # no TLS or login asked for
    assert "secret-token" not in capsys.readouterr().out


def test_console_sender_is_the_local_default(settings: Settings) -> None:
    assert isinstance(build_email_sender(settings), LocalDevEmailSender)
