"""Pick each capability's provider for a business: a connected system if there is an
active one, otherwise the built-in implementation."""

from __future__ import annotations

import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.custom_api import (
    CustomApiSecrets,
    CustomApiSettings,
    build_tools,
)
from voice_platform.integrations.models import Integration
from voice_platform.integrations.native_calendar import CalendarSettings, NativeCalendar
from voice_platform.integrations.ports import SchedulingProvider
from voice_platform.shared.crypto import SecretBox
from voice_platform.tools.base import ToolDefinition

NATIVE_CALENDAR = "native_calendar"


def custom_tools(
    box: SecretBox, organization_id: uuid.UUID, integrations: list[Integration], reserved: set[str]
) -> list[ToolDefinition]:
    """Tools from the business's own systems (custom API integrations)."""
    tools: list[ToolDefinition] = []
    taken = set(reserved)
    for row in integrations:
        if row.provider != "custom_api" or not row.credentials_encrypted:
            continue
        settings = CustomApiSettings.model_validate(row.settings)
        secrets = CustomApiSecrets.model_validate(
            json.loads(box.decrypt(row.credentials_encrypted))
        )
        for tool in build_tools(organization_id, settings, secrets, taken):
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
) -> SchedulingProvider:
    found = (
        integrations if integrations is not None else await active_integrations(sm, organization_id)
    )
    native = next((i for i in found if i.provider == NATIVE_CALENDAR), None)
    # (Connected calendars, e.g. Google Calendar, are chosen here once available.)
    settings = CalendarSettings.from_dict(native.settings if native else None)
    return NativeCalendar(sm, organization_id, config, settings)
