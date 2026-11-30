"""Pick each capability's provider for a business: a connected system if there is an
active one, otherwise the built-in implementation."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.models import Integration
from voice_platform.integrations.native_calendar import CalendarSettings, NativeCalendar
from voice_platform.integrations.ports import SchedulingProvider

NATIVE_CALENDAR = "native_calendar"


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
