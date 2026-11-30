"""Sending confirmation texts and emails.

Adapters (test outbox, Twilio SMS, SMTP email) only deliver; `RecordedMessaging` wraps
them so every message is stored once per idempotency key (a retry never texts twice) with
its outcome, and vendor errors become the platform's small error set.
"""

from __future__ import annotations

import asyncio
import smtplib
import socket
import ssl
import uuid
from email.message import EmailMessage

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.models import OutboundMessage
from voice_platform.integrations.ports import (
    IntegrationError,
    MessageReceipt,
    MessagingProvider,
    OutgoingMessage,
)
from voice_platform.knowledge.fetch import _is_public


class LocalOutbox:
    """Delivers nothing; the message is only recorded (shown on the Messages page)."""

    name = "local_outbox"

    async def send(self, message: OutgoingMessage) -> MessageReceipt:
        return MessageReceipt(self.name, f"local-{uuid.uuid4().hex[:12]}", "sent")


class TwilioSms:
    """Twilio Programmable Messaging: POST /2010-04-01/Accounts/{sid}/Messages.json."""

    name = "twilio_sms"
    BASE = "https://api.twilio.com"

    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        from_number: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._sid, self._token, self._from = account_sid, auth_token, from_number
        self._client = client

    async def send(self, message: OutgoingMessage) -> MessageReceipt:
        if message.channel != "sms":
            raise IntegrationError("invalid", "Twilio here sends text messages only.")
        client = self._client or httpx.AsyncClient(base_url=self.BASE, timeout=10)
        try:
            r = await client.post(
                f"/2010-04-01/Accounts/{self._sid}/Messages.json",
                data={"To": message.to, "From": self._from, "Body": message.body},
                auth=(self._sid, self._token),
            )
        except httpx.HTTPError as exc:
            raise IntegrationError("unavailable", "The SMS provider couldn't be reached.") from exc
        finally:
            if self._client is None:
                await client.aclose()
        if r.status_code in (401, 403):
            raise IntegrationError("unauthorized", "The SMS provider rejected the credentials.")
        if r.status_code == 429:
            raise IntegrationError("rate_limited", "The SMS provider is limiting requests.")
        if r.status_code >= 400:
            raise IntegrationError(
                "invalid", f"The SMS provider refused the message ({r.status_code})."
            )
        return MessageReceipt(self.name, str(r.json().get("sid") or ""), "sent")


class SmtpEmail:
    name = "smtp_email"

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        from_address: str,
        starttls: bool = True,
    ) -> None:
        self._host, self._port = host, port
        self._user, self._password = username, password
        self._from, self._starttls = from_address, starttls

    def _deliver(self, message: OutgoingMessage) -> None:
        # Only public mail servers: a business can't point this at our internal network.
        ips = {str(i[4][0]) for i in socket.getaddrinfo(self._host, self._port)}
        if not ips or not all(_is_public(ip) for ip in ips):
            raise IntegrationError("invalid", "That mail server address isn't allowed.")
        mail = EmailMessage()
        mail["From"], mail["To"] = self._from, message.to
        mail["Subject"] = message.subject or "Your booking"
        mail.set_content(message.body)
        with smtplib.SMTP(self._host, self._port, timeout=10) as smtp:
            if self._starttls:
                smtp.starttls(context=ssl.create_default_context())
            smtp.login(self._user, self._password)
            smtp.send_message(mail)

    async def send(self, message: OutgoingMessage) -> MessageReceipt:
        if message.channel != "email":
            raise IntegrationError("invalid", "This connection sends email only.")
        try:
            await asyncio.to_thread(self._deliver, message)
        except IntegrationError:
            raise
        except smtplib.SMTPAuthenticationError as exc:
            raise IntegrationError("unauthorized", "The mail server rejected the login.") from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise IntegrationError("unavailable", "The mail server couldn't be reached.") from exc
        return MessageReceipt(self.name, None, "sent")


class RecordedMessaging:
    """Records each message (once per idempotency key) and its delivery outcome."""

    def __init__(
        self,
        sm: async_sessionmaker[AsyncSession],
        organization_id: uuid.UUID,
        providers: dict[str, MessagingProvider],  # channel -> provider
    ) -> None:
        self._sm = sm
        self._org = organization_id
        self._providers = providers

    def channels(self) -> list[str]:
        return sorted(self._providers)

    async def send(self, message: OutgoingMessage) -> MessageReceipt:
        provider = self._providers.get(message.channel)
        if provider is None:
            raise IntegrationError("unavailable", f"No {message.channel} connection is set up.")
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            existing = await s.scalar(
                select(OutboundMessage).where(
                    OutboundMessage.idempotency_key == message.idempotency_key
                )
            )
            if existing is not None and existing.status == "sent":
                return MessageReceipt(existing.provider, existing.provider_message_id, "sent")
            if existing is None:
                existing = OutboundMessage(
                    organization_id=self._org,
                    channel=message.channel,
                    to_address=message.to,
                    body=message.body,
                    provider=provider.name,
                    call_id=message.call_id,
                    idempotency_key=message.idempotency_key,
                )
                s.add(existing)
                await s.flush()
            row_id = existing.id
        try:
            receipt = await provider.send(message)
            error = None
        except IntegrationError as exc:
            receipt, error = MessageReceipt(provider.name, None, "failed"), exc
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            row = await s.get(OutboundMessage, row_id, with_for_update=True)
            assert row is not None
            row.status = receipt.status
            row.provider_message_id = receipt.provider_message_id
            row.error = error.message[:300] if error else None
        if error is not None:
            raise error
        return receipt
