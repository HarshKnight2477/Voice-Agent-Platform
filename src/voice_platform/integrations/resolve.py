"""Pick each capability's provider for a business: a connected system if there is an
active one, otherwise the built-in implementation."""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.custom_api import (
    CustomApiSecrets,
    CustomApiSettings,
    build_tools,
)
from voice_platform.integrations.google_calendar import (
    GoogleCalendarClient,
    GoogleCalendarScheduling,
    GoogleSecrets,
)
from voice_platform.integrations.models import Integration
from voice_platform.integrations.native_calendar import CalendarSettings, NativeCalendar
from voice_platform.integrations.ports import SchedulingProvider
from voice_platform.shared.config import Settings
from voice_platform.shared.crypto import SecretBox
from voice_platform.shared.logging import get_logger
from voice_platform.tools.base import ToolDefinition

log = get_logger(__name__)

NATIVE_CALENDAR = "native_calendar"


def _skip(row: Integration, exc: Exception) -> None:
    """A connected system that can't be used (unreadable credentials, settings from an older
    version) is left out; the call goes on with everything else."""
    log.error(
        "integration.skipped",
        integration_id=str(row.id),
        provider=row.provider,
        error=type(exc).__name__,
    )


def custom_tools(
    box: SecretBox, organization_id: uuid.UUID, integrations: list[Integration], reserved: set[str]
) -> list[ToolDefinition]:
    """Tools from the business's own systems (custom API integrations)."""
    tools: list[ToolDefinition] = []
    taken = set(reserved)
    for row in integrations:
        if row.provider != "custom_api" or not row.credentials_encrypted:
            continue
        try:
            settings = CustomApiSettings.model_validate(row.settings)
            secrets = CustomApiSecrets.model_validate(
                json.loads(box.decrypt(row.credentials_encrypted))
            )
            built = build_tools(organization_id, settings, secrets, taken)
        except Exception as exc:
            _skip(row, exc)
            continue
        for tool in built:
            taken.add(tool.name)
            tools.append(tool)
    return tools


async def active_integrations(
    sm: async_sessionmaker[AsyncSession], organization_id: uuid.UUID
) -> list[Integration]:
    async with tenant_transaction(sm, org_id=organization_id, user_id=None) as s:
        return list(
            await s.scalars(
                select(Integration).where(
                    Integration.deleted_at.is_(None), Integration.status == "active"
                )
            )
        )


async def scheduling_for(
    sm: async_sessionmaker[AsyncSession],
    organization_id: uuid.UUID,
    config: AgentConfig,
    integrations: list[Integration] | None = None,
    *,
    app: Settings | None = None,
    box: SecretBox | None = None,
) -> SchedulingProvider:
    found = (
        integrations if integrations is not None else await active_integrations(sm, organization_id)
    )
    native = next((i for i in found if i.provider == NATIVE_CALENDAR), None)
    calendar = NativeCalendar(
        sm, organization_id, config, CalendarSettings.from_dict(native.settings if native else None)
    )
    try:
        client = google_client_for(sm, organization_id, found, app=app, box=box)
    except Exception as exc:
        _skip(next(i for i in found if i.provider == "google_calendar"), exc)
        client = None  # bookings still work, in the platform's own calendar
    if client is None:
        return calendar
    return GoogleCalendarScheduling(calendar, client, sm, organization_id, config.business.name)


def google_client_for(
    sm: async_sessionmaker[AsyncSession],
    organization_id: uuid.UUID,
    integrations: list[Integration],
    *,
    app: Settings | None,
    box: SecretBox | None,
) -> GoogleCalendarClient | None:
    """The business's Google Calendar client, if it has one connected and the platform has
    Google sign-in set up."""
    google = next((i for i in integrations if i.provider == "google_calendar"), None)
    if google is None or app is None or box is None or not app.google_oauth_client_id:
        return None
    secret = app.google_oauth_client_secret
    return GoogleCalendarClient(
        client_id=app.google_oauth_client_id,
        client_secret=secret.get_secret_value() if secret else "",
        tokens=GoogleSecrets.model_validate(
            json.loads(box.decrypt(google.credentials_encrypted or ""))
        ),
        calendar_id=str(google.settings.get("calendar_id", "primary")),
        save_tokens=_saver(sm, box, organization_id, google.id),
        mark_reauth=_reauth(sm, organization_id, google.id),
    )


def _saver(
    sm: async_sessionmaker[AsyncSession], box: SecretBox, org: uuid.UUID, integration_id: uuid.UUID
) -> Any:
    async def save(tokens: GoogleSecrets) -> None:
        async with tenant_transaction(sm, org_id=org, user_id=None) as s:
            row = await s.get(Integration, integration_id, with_for_update=True)
            if row is not None:
                row.credentials_encrypted = box.encrypt(tokens.model_dump_json())

    return save


def _reauth(sm: async_sessionmaker[AsyncSession], org: uuid.UUID, integration_id: uuid.UUID) -> Any:
    async def mark(reason: str) -> None:
        async with tenant_transaction(sm, org_id=org, user_id=None) as s:
            row = await s.get(Integration, integration_id, with_for_update=True)
            if row is not None:
                row.status = "needs_reauth"
                row.last_error = reason[:300]

    return mark


async def mcp_tools_for(
    box: SecretBox,
    organization_id: uuid.UUID,
    integrations: list[Integration],
    reserved: set[str],
    connector_factory: Any = None,
) -> list[ToolDefinition]:
    """Approved tools from the business's MCP servers. A server that is down or slow is
    skipped (logged); the call goes on with everything else."""
    from voice_platform.integrations import mcp_tools

    make = connector_factory or mcp_tools.SdkConnector
    tools: list[ToolDefinition] = []
    taken = set(reserved)
    for row in integrations:
        if row.provider != "mcp_server":
            continue
        try:
            settings = mcp_tools.McpServerSettings.model_validate(row.settings)
            secrets = mcp_tools.McpServerSecrets.model_validate(
                json.loads(box.decrypt(row.credentials_encrypted))
                if row.credentials_encrypted
                else {}
            )
            connector = make(settings.url, secrets.bearer_token)
        except Exception as exc:
            _skip(row, exc)
            continue
        try:
            listed = await connector.list_tools()
        except Exception as exc:
            log.warning("mcp.list_failed", integration_id=str(row.id), error=type(exc).__name__)
            continue
        built, skipped = mcp_tools.build_tools(organization_id, settings, connector, listed, taken)
        if skipped:
            log.info("mcp.tools_skipped", integration_id=str(row.id), skipped=skipped)
        for tool in built:
            taken.add(tool.name)
            tools.append(tool)
    return tools
