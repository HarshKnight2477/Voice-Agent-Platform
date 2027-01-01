"""Outgoing account emails behind a small port.

Locally, LocalDevEmailSender writes the link to the console so sign-up and password reset
can be tried end to end; it refuses to run in staging or production. Hosted environments
send through any SMTP server (EMAIL_PROVIDER=smtp).
"""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

from voice_platform.shared.config import Environment, Settings
from voice_platform.shared.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class AccountEmail:
    to: str
    kind: str  # "verify_email" | "reset_password" | "invitation" | "usage_80" | "usage_100"
    # | "caller_message" | "caller_emergency" | "caller_transfer_failed"
    # | "calls_failing" | "backups_stopped" | "disk_nearly_full" (to the operator)
    link: str


class EmailSender(Protocol):
    async def send(self, email: AccountEmail) -> None: ...


class LocalDevEmailSender:
    def __init__(self, settings: Settings) -> None:
        if settings.app_env not in (Environment.LOCAL, Environment.TEST):
            raise RuntimeError("LocalDevEmailSender must not be used outside local/test")

    async def send(self, email: AccountEmail) -> None:
        # Local development only: the link contains a live single-use token.
        print(f"\n[dev email] {email.kind} for {email.to}: {email.link}\n")
        log.info("email.sent_dev", kind=email.kind)


_SUBJECTS = {
    "verify_email": "Confirm your email address",
    "reset_password": "Reset your password",
    "invitation": "You've been invited to join a business",
    "usage_80": "You've used 80% of this month's call allowance",
    "usage_100": "This month's call allowance is used up",
    "backups_stopped": "Backups have stopped",
    "disk_nearly_full": "The server's disk is nearly full",
    "service_key_refused": "An AI service refused your key",
    "service_no_credit": "An AI service is out of credit",
    "platform_changed": "Your platform's settings were changed",
    "service_too_busy": "An AI service can't keep up with your calls",
    "two_step_on": "Two-step sign-in is on",
    "caller_message": "A caller left you a message",
    "caller_emergency": "Urgent: a caller described an emergency",
    "caller_transfer_failed": "A caller asked for a person, and nobody answered",
    "calls_failing": "A call failed",
    "two_step_off": "Two-step sign-in was switched off",
    "backup_code_used": "A backup code was used to sign in",
}
_BODIES = {
    "verify_email": "Confirm your email address by opening this link:",
    "reset_password": (
        "Someone asked to reset your password. If it was you, open this link to choose a new "
        "one. If not, you can ignore this email."
    ),
    "invitation": "You've been invited to help manage voice agents. Open this link to join:",
    "usage_80": (
        "Your voice agents have used 80% of this month's allowance. When it is used up, "
        "outgoing calls and test calls stop until next month. Incoming calls are still "
        "answered. See your usage:"
    ),
    "usage_100": (
        "Your voice agents have used all of this month's allowance. Outgoing calls and test "
        "calls have stopped until next month. Incoming calls are still answered. See your usage:"
    ),
    "backups_stopped": (
        "There has been no good backup for a while. If the server broke now, everything since "
        "the last one would be lost. On the server, look at: docker compose logs backup. "
        "This is about:"
    ),
    "disk_nearly_full": (
        "The server's disk is at least 85% full. When it is full, calls can't be saved and the "
        "database stops. Remove old files or get a bigger disk. This is about:"
    ),
    "service_key_refused": (
        "An online AI service refused your key, so calls that need it are failing. Make a new "
        "key on the service's website and paste it on the AI services page:"
    ),
    "service_no_credit": (
        "An online AI service says your account is out of credit, so calls that need it are "
        "failing. Add credit on the service's website, or switch to another service here:"
    ),
    "caller_message": (
        "Your agent took a message from a caller, who expects to hear back. Read it here:"
    ),
    "caller_emergency": (
        "A caller described what sounds like an emergency. The agent told them to call the "
        "emergency number. Read what was said, and call them if you can:"
    ),
    "caller_transfer_failed": (
        "A caller asked to speak to a person, but your number didn't answer. They may be "
        "waiting for a call back. See the call:"
    ),
    "calls_failing": (
        "At least one call was cut short by a fault on the platform, and the caller heard an "
        "apology or nothing. More of these are not emailed for an hour. Look at the worker's log "
        "on the server that runs:"
    ),
    "two_step_on": (
        "Signing in to your account now needs a code from your authenticator app. Every other "
        "browser was signed out. If this wasn't you, reset your password now:"
    ),
    "two_step_off": (
        "Signing in to your account needs only the password again. If this wasn't you, reset "
        "your password now and switch two-step sign-in back on:"
    ),
    "backup_code_used": (
        "Somebody signed in to your account with one of your backup codes. If it wasn't you, "
        "reset your password now. Each code works once; make new ones on your account page:"
    ),
    "platform_changed": (
        "Somebody signed in as you changed the AI services, or who may sign up. If it wasn't "
        "you, reset your password now: that signs out everybody. See what was changed:"
    ),
    "service_too_busy": (
        "An online AI service refused some requests because there were too many at once. Some "
        "callers may have waited or heard an apology. Ask the service for a higher limit, or "
        "lower the number of calls at once here:"
    ),
}


class SmtpEmailSender:
    """Sends account emails through the platform's own SMTP server (not a business's).

    A failed send is logged, not raised: the person can ask for the email again, and the
    request that triggered it (sign-up, invitation) still succeeds."""

    def __init__(self, settings: Settings) -> None:
        if not (settings.smtp_host and settings.smtp_from):
            raise RuntimeError("SMTP_HOST and SMTP_FROM must be set for EMAIL_PROVIDER=smtp")
        self._host, self._port = settings.smtp_host, settings.smtp_port
        self._user = settings.smtp_username
        self._password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
        self._from, self._starttls = settings.smtp_from, settings.smtp_starttls

    def _message(self, email: AccountEmail) -> EmailMessage:
        mail = EmailMessage()
        mail["From"], mail["To"] = self._from, email.to
        mail["Subject"] = _SUBJECTS.get(email.kind, "A message about your account")
        intro = _BODIES.get(email.kind, "Open this link:")
        one_time = email.kind in ("verify_email", "reset_password", "invitation")
        note = "\nThis link works once and expires soon.\n" if one_time else ""
        mail.set_content(f"{intro}\n\n{email.link}\n{note}")
        return mail

    def _deliver(self, email: AccountEmail) -> None:
        with smtplib.SMTP(self._host, self._port, timeout=10) as smtp:
            if self._starttls:
                smtp.starttls(context=ssl.create_default_context())
            if self._user:
                smtp.login(self._user, self._password)
            smtp.send_message(self._message(email))

    async def send(self, email: AccountEmail) -> None:
        try:
            await asyncio.to_thread(self._deliver, email)
        except (OSError, smtplib.SMTPException) as exc:
            # Never log the link: it holds a live single-use token.
            log.error("email.failed", kind=email.kind, error=type(exc).__name__)
            return
        log.info("email.sent", kind=email.kind)


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.email_provider == "smtp":
        return SmtpEmailSender(settings)
    return LocalDevEmailSender(settings)
