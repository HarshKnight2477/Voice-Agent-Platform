"""Connecting, configuring, testing and disconnecting a business's integrations."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.catalog import PROVIDERS, ProviderInfo
from voice_platform.integrations.messaging import (
    LocalOutbox,
    RecordedMessaging,
    SmtpEmail,
    TwilioSms,
)
from voice_platform.integrations.models import Integration
from voice_platform.integrations.ports import IntegrationError, MessagingProvider
from voice_platform.shared.crypto import SecretBox
from voice_platform.shared.logging import get_logger

log = get_logger(__name__)


class IntegrationSetupError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _validate(model: type[BaseModel], data: dict[str, Any], what: str) -> BaseModel:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        field = ".".join(str(p) for p in first["loc"]) or what
        raise IntegrationSetupError(
            "invalid_settings", f"{what} {field}: {first['msg']}", 422
        ) from None


def _provider(key: str) -> ProviderInfo:
    info = PROVIDERS.get(key)
    if info is None or not info.available:
        raise IntegrationSetupError("unknown_provider", "That integration isn't available.", 404)
    return info


async def connect(
    s: AsyncSession,
    box: SecretBox,
    *,
    org_id: uuid.UUID,
    provider: str,
    display_name: str | None,
    secrets: dict[str, Any],
    settings: dict[str, Any],
    oauth: bool = False,
) -> Integration:
    info = _provider(provider)
    if info.auth == "oauth2" and not oauth:
        raise IntegrationSetupError(
            "use_sign_in", f"Connect {info.name} by signing in with the provider.", 422
        )
    secret_obj = _validate(info.secrets_model, secrets, "Credentials")
    settings_obj = _validate(info.settings_model, settings, "Setting")
    if info.single:
        existing = await s.scalar(
            select(Integration.id).where(
                Integration.provider == provider, Integration.deleted_at.is_(None)
            )
        )
        if existing is not None:
            raise IntegrationSetupError(
                "already_connected", f"{info.name} is already connected.", 409
            )
    secret_json = secret_obj.model_dump(mode="json")
    integration = Integration(
        organization_id=org_id,
        provider=provider,
        display_name=(display_name or info.name)[:100],
        credentials_encrypted=box.encrypt(json.dumps(secret_json)) if secret_json else None,
        settings=settings_obj.model_dump(mode="json"),
    )
    s.add(integration)
    await s.flush()
    await s.refresh(integration)
    return integration


async def get(s: AsyncSession, integration_id: uuid.UUID, *, lock: bool = False) -> Integration:
    stmt = select(Integration).where(
        Integration.id == integration_id, Integration.deleted_at.is_(None)
    )
    row = await s.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise IntegrationSetupError("not_found", "Integration not found.", 404)
    return row


async def update(
    s: AsyncSession,
    box: SecretBox,
    integration_id: uuid.UUID,
    *,
    settings: dict[str, Any] | None,
    secrets: dict[str, Any] | None,
    enabled: bool | None,
) -> Integration:
    row = await get(s, integration_id, lock=True)
    info = _provider(row.provider)
    if settings is not None:
        row.settings = _validate(
            info.settings_model, {**row.settings, **settings}, "Setting"
        ).model_dump(mode="json")
    if secrets is not None:
        secret_json = _validate(info.secrets_model, secrets, "Credentials").model_dump(mode="json")
        row.credentials_encrypted = box.encrypt(json.dumps(secret_json)) if secret_json else None
        if row.status == "needs_reauth":
            row.status = "active"
    if enabled is not None:
        row.status = "active" if enabled else "disabled"
    await s.flush()
    await s.refresh(row)
    return row


async def disconnect(s: AsyncSession, integration_id: uuid.UUID) -> None:
    row = await get(s, integration_id, lock=True)
    row.deleted_at = datetime.now(UTC)
    row.status = "disabled"
    row.credentials_encrypted = None  # nothing secret is kept after disconnecting


def secrets_of(box: SecretBox, row: Integration) -> dict[str, Any]:
    if not row.credentials_encrypted:
        return {}
    data: dict[str, Any] = json.loads(box.decrypt(row.credentials_encrypted))
    return data


def messaging_adapter(box: SecretBox, row: Integration) -> MessagingProvider | None:
    secrets, settings = secrets_of(box, row), row.settings
    if row.provider == "local_outbox":
        return LocalOutbox()
    if row.provider == "twilio_sms":
        return TwilioSms(secrets["account_sid"], secrets["auth_token"], settings["from_number"])
    if row.provider == "smtp_email":
        return SmtpEmail(
            settings["host"],
            int(settings["port"]),
            secrets["username"],
            secrets["password"],
            settings["from_address"],
            bool(settings.get("starttls", True)),
        )
    return None


def messaging_for(
    sm: async_sessionmaker[AsyncSession],
    box: SecretBox,
    organization_id: uuid.UUID,
    integrations: list[Integration],
) -> RecordedMessaging | None:
    """The provider for each channel. Real providers win over the test outbox."""
    by_channel: dict[str, MessagingProvider] = {}
    # Test outbox first, so a real provider for the same channel replaces it.
    for row in sorted(integrations, key=lambda i: i.provider != "local_outbox"):
        info = PROVIDERS.get(row.provider)
        if info is None:
            continue
        try:
            adapter = messaging_adapter(box, row)
        except Exception as exc:  # unreadable credentials: calls go on without this channel
            log.error(
                "integration.skipped",
                integration_id=str(row.id),
                provider=row.provider,
                error=type(exc).__name__,
            )
            continue
        if adapter is None:
            continue
        for capability in info.capabilities:
            if capability in ("sms", "email"):
                by_channel[capability] = adapter
    return RecordedMessaging(sm, organization_id, by_channel) if by_channel else None


async def check(
    sm: async_sessionmaker[AsyncSession],
    box: SecretBox,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    integration_id: uuid.UUID,
) -> Integration:
    """A cheap connection check, recorded on the integration (status + last error)."""
    async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
        row = await get(s, integration_id)
        provider = row.provider
        try:
            secrets, settings = secrets_of(box, row), dict(row.settings)
        except Exception:
            secrets, settings = {}, {}
    error: str | None = None
    try:
        await _probe(provider, secrets, settings)
    except IntegrationError as exc:
        error = exc.message
    async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
        row = await get(s, integration_id, lock=True)
        row.last_checked_at = datetime.now(UTC)
        row.last_error = error
        if row.status != "disabled":
            row.status = "error" if error else "active"
        await s.flush()
        await s.refresh(row)
        return row


async def _probe(provider: str, secrets: dict[str, Any], settings: dict[str, Any]) -> None:
    import httpx

    if provider == "twilio_sms":
        try:
            async with httpx.AsyncClient(base_url=TwilioSms.BASE, timeout=10) as c:
                r = await c.get(
                    f"/2010-04-01/Accounts/{secrets['account_sid']}.json",
                    auth=(secrets["account_sid"], secrets["auth_token"]),
                )
        except httpx.HTTPError as exc:
            raise IntegrationError("unavailable", "Twilio couldn't be reached.") from exc
        if r.status_code != 200:
            raise IntegrationError("unauthorized", "Twilio rejected these credentials.")
    elif provider == "smtp_email":
        import asyncio
        import smtplib

        def _login() -> None:
            from voice_platform.shared.net_guard import smtp_public

            try:
                smtp = smtp_public(settings["host"], int(settings["port"]))
            except LookupError as exc:
                raise IntegrationError(
                    "invalid", "That mail server address isn't allowed."
                ) from exc
            with smtp:
                if settings.get("starttls", True):
                    import ssl

                    smtp.starttls(context=ssl.create_default_context())
                smtp.login(secrets["username"], secrets["password"])

        try:
            await asyncio.to_thread(_login)
        except IntegrationError:
            raise
        except smtplib.SMTPAuthenticationError as exc:
            raise IntegrationError("unauthorized", "The mail server rejected the login.") from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise IntegrationError("unavailable", "The mail server couldn't be reached.") from exc
    elif provider == "mcp_server":
        from voice_platform.integrations import mcp_tools

        conf = mcp_tools.McpServerSettings.model_validate(settings)
        connector = mcp_tools.SdkConnector(conf.url, str(secrets.get("bearer_token", "")))
        try:
            skipped = await mcp_tools.probe(conf, connector)
        except Exception as exc:
            raise IntegrationError("unavailable", "The MCP server couldn't be reached.") from exc
        if skipped:
            raise IntegrationError(
                "invalid", "Some approved tools can't be used: " + "; ".join(skipped)[:250]
            )
    # Built-in providers have nothing to check.
