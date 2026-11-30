"""/api/v1/integrations, /api/v1/bookings and /api/v1/outbound-messages."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from voice_platform.api.dependencies import AppSettings, AuthContext, Meta, SessionMaker, require
from voice_platform.api.errors import AppError
from voice_platform.audit.models import AuditLog
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations import service
from voice_platform.integrations.catalog import PROVIDERS
from voice_platform.integrations.models import Booking, Integration, OutboundMessage
from voice_platform.shared.crypto import SecretBox
from voice_platform.tenancy.permissions import Permission

router = APIRouter(prefix="/api/v1", tags=["integrations"])


def _err(exc: service.IntegrationSetupError) -> AppError:
    return AppError(exc.status, exc.code, exc.message)


class ProviderOut(BaseModel):
    key: str
    name: str
    description: str
    capabilities: list[str]
    auth: str
    available: bool
    secrets_schema: dict[str, Any]
    settings_schema: dict[str, Any]


class IntegrationOut(BaseModel):
    id: uuid.UUID
    provider: str
    display_name: str
    status: str
    capabilities: list[str]
    settings: dict[str, Any]
    has_credentials: bool  # credentials themselves are never returned
    last_error: str | None
    last_checked_at: datetime | None
    created_at: datetime


class IntegrationCreate(BaseModel):
    provider: str = Field(max_length=40)
    display_name: str | None = Field(default=None, max_length=100)
    secrets: dict[str, Any] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)


class IntegrationUpdate(BaseModel):
    settings: dict[str, Any] | None = None
    secrets: dict[str, Any] | None = None
    enabled: bool | None = None


def _out(row: Integration) -> IntegrationOut:
    info = PROVIDERS.get(row.provider)
    return IntegrationOut(
        id=row.id,
        provider=row.provider,
        display_name=row.display_name,
        status=row.status,
        capabilities=list(info.capabilities) if info else [],
        settings=row.settings,
        has_credentials=row.credentials_encrypted is not None,
        last_error=row.last_error,
        last_checked_at=row.last_checked_at,
        created_at=row.created_at,
    )


def _audit(
    ctx: AuthContext, meta: Any, action: str, target: uuid.UUID, details: dict[str, Any]
) -> AuditLog:
    return AuditLog(
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action=action,
        target_type="integration",
        target_id=str(target),
        ip_address=meta.ip,
        request_id=meta.request_id,
        details=details,
    )


@router.get("/integrations/providers")
async def list_providers(_: AuthContext = require(Permission.ORG_READ)) -> list[ProviderOut]:
    return [
        ProviderOut(
            key=p.key,
            name=p.name,
            description=p.description,
            capabilities=list(p.capabilities),
            auth=p.auth,
            available=p.available,
            secrets_schema=p.secrets_model.model_json_schema(),
            settings_schema=p.settings_model.model_json_schema(),
        )
        for p in PROVIDERS.values()
    ]


@router.get("/integrations")
async def list_integrations(
    sm: SessionMaker, ctx: AuthContext = require(Permission.INTEGRATIONS_MANAGE)
) -> list[IntegrationOut]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        rows = list(
            await s.scalars(
                select(Integration)
                .where(Integration.deleted_at.is_(None))
                .order_by(Integration.created_at)
                .limit(100)
            )
        )
    return [_out(r) for r in rows]


@router.post("/integrations", status_code=status.HTTP_201_CREATED)
async def connect_integration(
    body: IntegrationCreate,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.INTEGRATIONS_MANAGE),
) -> IntegrationOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            row = await service.connect(
                s,
                SecretBox.from_settings(settings),
                org_id=ctx.organization_id,
                provider=body.provider,
                display_name=body.display_name,
                secrets=body.secrets,
                settings=body.settings,
            )
        except service.IntegrationSetupError as exc:
            raise _err(exc) from None
        s.add(_audit(ctx, meta, "integration.connected", row.id, {"provider": row.provider}))
        return _out(row)


@router.patch("/integrations/{integration_id}")
async def update_integration(
    integration_id: uuid.UUID,
    body: IntegrationUpdate,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.INTEGRATIONS_MANAGE),
) -> IntegrationOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            row = await service.update(
                s,
                SecretBox.from_settings(settings),
                integration_id,
                settings=body.settings,
                secrets=body.secrets,
                enabled=body.enabled,
            )
        except service.IntegrationSetupError as exc:
            raise _err(exc) from None
        s.add(
            _audit(
                ctx,
                meta,
                "integration.updated",
                row.id,
                {"fields": sorted(k for k, v in body.model_dump().items() if v is not None)},
            )
        )
        return _out(row)


@router.post("/integrations/{integration_id}/check")
async def check_integration(
    integration_id: uuid.UUID,
    sm: SessionMaker,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.INTEGRATIONS_MANAGE),
) -> IntegrationOut:
    try:
        row = await service.check(
            sm,
            SecretBox.from_settings(settings),
            org_id=ctx.organization_id,
            user_id=ctx.user_id,
            integration_id=integration_id,
        )
    except service.IntegrationSetupError as exc:
        raise _err(exc) from None
    return _out(row)


@router.delete("/integrations/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_integration(
    integration_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    ctx: AuthContext = require(Permission.INTEGRATIONS_MANAGE),
) -> None:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await service.disconnect(s, integration_id)
        except service.IntegrationSetupError as exc:
            raise _err(exc) from None
        s.add(_audit(ctx, meta, "integration.disconnected", integration_id, {}))


# ---------------------------------------------------------------- bookings and messages


class BookingOut(BaseModel):
    id: uuid.UUID
    reference: str
    kind: str
    status: str
    starts_at: datetime
    ends_at: datetime
    party_size: int
    customer_name: str
    customer_phone: str | None
    service: str
    source: str
    call_id: str | None
    created_at: datetime


@router.get("/bookings")
async def list_bookings(
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.CALLS_READ),
    start: Annotated[datetime | None, Query(alias="from")] = None,
    days: Annotated[int, Query(ge=1, le=92)] = 14,
) -> list[BookingOut]:
    begin = start or datetime.now(UTC) - timedelta(hours=12)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        rows = list(
            await s.scalars(
                select(Booking)
                .where(Booking.starts_at >= begin, Booking.starts_at < begin + timedelta(days=days))
                .order_by(Booking.starts_at)
                .limit(1000)
            )
        )
    return [
        BookingOut(
            id=b.id,
            reference=b.reference,
            kind=b.kind,
            status=b.status,
            starts_at=b.starts_at,
            ends_at=b.ends_at,
            party_size=b.party_size,
            customer_name=b.customer_name,
            customer_phone=b.customer_phone,
            service=b.service,
            source=b.source,
            call_id=b.call_id,
            created_at=b.created_at,
        )
        for b in rows
    ]


@router.post("/bookings/{booking_id}/cancel")
async def cancel_booking(
    booking_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> dict[str, str]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        b = await s.get(Booking, booking_id, with_for_update=True)
        if b is None:
            raise AppError(404, "not_found", "Booking not found.")
        if b.status != "cancelled":
            b.status = "cancelled"
            b.cancelled_at = datetime.now(UTC)
        s.add(
            AuditLog(
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                action="booking.cancelled",
                target_type="booking",
                target_id=str(booking_id),
                ip_address=meta.ip,
                request_id=meta.request_id,
                details={"reference": b.reference},
            )
        )
        return {"status": b.status}


class MessageOut(BaseModel):
    id: uuid.UUID
    channel: str
    to_address: str
    body: str
    provider: str
    status: str
    error: str | None
    created_at: datetime


@router.get("/outbound-messages")
async def list_messages(
    sm: SessionMaker, ctx: AuthContext = require(Permission.CALLS_READ)
) -> list[MessageOut]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        rows = list(
            await s.scalars(
                select(OutboundMessage).order_by(OutboundMessage.created_at.desc()).limit(100)
            )
        )
    return [
        MessageOut(
            id=m.id,
            channel=m.channel,
            to_address=m.to_address,
            body=m.body,
            provider=m.provider,
            status=m.status,
            error=m.error,
            created_at=m.created_at,
        )
        for m in rows
    ]
