"""/api/v1/integrations, /api/v1/bookings and /api/v1/outbound-messages."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from voice_platform.agents.config_schema import DayHours
from voice_platform.api.dependencies import AppSettings, AuthContext, Meta, SessionMaker, require
from voice_platform.api.errors import AppError
from voice_platform.audit.models import AuditLog
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations import google_calendar, service
from voice_platform.integrations.catalog import PROVIDERS
from voice_platform.integrations.diary import CalendarSettings, ClosedDate
from voice_platform.integrations.models import Booking, Integration, OutboundMessage
from voice_platform.integrations.ports import IntegrationError
from voice_platform.shared.crypto import SecretBox
from voice_platform.tenancy.models import Organization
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


class McpDiscoverIn(BaseModel):
    url: str = Field(max_length=300)
    bearer_token: str = Field(default="", max_length=2000)


class McpToolOut(BaseModel):
    name: str
    description: str
    usable: bool
    reason: str | None


@router.post("/integrations/mcp/discover")
async def discover_mcp_tools(
    body: McpDiscoverIn,
    _: AuthContext = require(Permission.INTEGRATIONS_MANAGE),
) -> list[McpToolOut]:
    """The tools an MCP server offers, so the owner can choose which ones to approve.
    Nothing is saved; the same address checks as at call time apply."""
    from voice_platform.integrations import mcp_tools
    from voice_platform.tools.catalog import PLATFORM_TOOLS

    if not body.url.startswith("https://"):
        raise AppError(422, "invalid", "The address must start with https://")
    try:
        listed = await mcp_tools.SdkConnector(body.url, body.bearer_token).list_tools()
    except Exception:
        raise AppError(502, "unavailable", "That MCP server couldn't be reached.") from None
    reserved = {t.name for t in PLATFORM_TOOLS}
    return [
        McpToolOut(
            name=t.name[:100],
            description=" ".join(t.description.split())[:300],
            usable=(reason := mcp_tools.usable(t, reserved)) is None,
            reason=reason,
        )
        for t in listed[:100]
    ]


@router.delete("/integrations/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_integration(
    integration_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.INTEGRATIONS_MANAGE),
) -> None:
    box = SecretBox.from_settings(settings)
    token: str | None = None
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            row = await service.get(s, integration_id)
            if row.provider == "google_calendar" and row.credentials_encrypted:
                token = service.secrets_of(box, row).get("refresh_token")
            await service.disconnect(s, integration_id)
        except service.IntegrationSetupError as exc:
            raise _err(exc) from None
        s.add(_audit(ctx, meta, "integration.disconnected", integration_id, {}))
    if token:
        await google_calendar.revoke(token)


# ---------------------------------------------------------------- Google sign-in


def _google_redirect(settings: Any) -> str:
    return str(settings.public_app_url).rstrip("/") + "/api/v1/integrations/oauth/google/callback"


class AuthorizeOut(BaseModel):
    authorize_url: str


@router.post("/integrations/google_calendar/authorize")
async def google_authorize(
    settings: AppSettings, ctx: AuthContext = require(Permission.INTEGRATIONS_MANAGE)
) -> AuthorizeOut:
    if not settings.google_oauth_client_id:
        raise AppError(409, "not_configured", "Google sign-in isn't set up on this platform yet.")
    return AuthorizeOut(
        authorize_url=google_calendar.start_authorization(
            SecretBox.from_settings(settings),
            client_id=settings.google_oauth_client_id,
            redirect_uri=_google_redirect(settings),
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
        )
    )


@router.get("/integrations/oauth/google/callback", include_in_schema=False)
async def google_callback(
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    code: str | None = None,
    state: str = "",
    error: str | None = None,
    ctx: AuthContext = require(Permission.INTEGRATIONS_MANAGE),
) -> RedirectResponse:
    """Google sends the browser back here. The encrypted state must match the signed-in
    business and user, so a callback can't attach a calendar to someone else's account."""
    back = settings.public_app_url.rstrip("/") + "/integrations"
    box = SecretBox.from_settings(settings)
    try:
        st = google_calendar.read_state(box, state)
    except IntegrationError:
        return RedirectResponse(back + "?error=invalid_state", status_code=303)
    if st.organization_id != ctx.organization_id or st.user_id != ctx.user_id:
        return RedirectResponse(back + "?error=invalid_state", status_code=303)
    if error or not code:
        return RedirectResponse(back + "?error=declined", status_code=303)
    secret = settings.google_oauth_client_secret
    try:
        tokens = await google_calendar.exchange_code(
            client_id=settings.google_oauth_client_id,
            client_secret=secret.get_secret_value() if secret else "",
            redirect_uri=_google_redirect(settings),
            code=code,
            code_verifier=st.code_verifier,
        )
    except IntegrationError:
        return RedirectResponse(back + "?error=google_refused", status_code=303)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        existing = await s.scalar(
            select(Integration).where(
                Integration.provider == "google_calendar", Integration.deleted_at.is_(None)
            )
        )
        if existing is not None:  # reconnect: replace the tokens
            existing.credentials_encrypted = box.encrypt(tokens.model_dump_json())
            existing.status, existing.last_error = "active", None
            row_id = existing.id
        else:
            row = await service.connect(
                s,
                box,
                org_id=ctx.organization_id,
                provider="google_calendar",
                display_name=None,
                secrets=tokens.model_dump(),
                settings={},
                oauth=True,
            )
            row_id = row.id
        s.add(_audit(ctx, meta, "integration.connected", row_id, {"provider": "google_calendar"}))
    return RedirectResponse(back + "?connected=google_calendar", status_code=303)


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
    staff: str
    source: str
    call_id: str | None
    created_at: datetime


def booking_out(b: Booking) -> BookingOut:
    return BookingOut(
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
        staff=b.staff,
        source=b.source,
        call_id=b.call_id,
        created_at=b.created_at,
    )


class PersonOut(BaseModel):
    name: str
    role: str
    hours: dict[str, list[DayHours]]  # empty: the business's opening hours


class BookingCalendarOut(BaseModel):
    """What the calendar view needs besides the bookings."""

    timezone: str
    staff: list[PersonOut]
    closed_dates: list[ClosedDate]
    away: dict[str, list[date]]


@router.get("/bookings/calendar")
async def booking_calendar(
    sm: SessionMaker, ctx: AuthContext = require(Permission.CALLS_READ)
) -> BookingCalendarOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        org = await s.get(Organization, ctx.organization_id)
        row = await s.scalar(
            select(Integration).where(
                Integration.provider == "native_calendar",
                Integration.deleted_at.is_(None),
                Integration.status == "active",
            )
        )
    settings = CalendarSettings.from_dict(row.settings if row else None)
    return BookingCalendarOut(
        timezone=org.timezone if org else "UTC",
        staff=[PersonOut(name=m.name, role=m.role, hours=dict(m.hours)) for m in settings.staff],
        closed_dates=list(settings.closed_dates),
        away={m.name: m.away for m in settings.staff if m.away},
    )


@router.get("/bookings")
async def list_bookings(
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.CALLS_READ),
    start: Annotated[datetime | None, Query(alias="from")] = None,
    days: Annotated[int, Query(ge=1, le=92)] = 14,
    call_id: Annotated[uuid.UUID | None, Query(description="Made on this call, any date")] = None,
) -> list[BookingOut]:
    begin = start or datetime.now(UTC) - timedelta(hours=12)
    which = (
        (Booking.call_id == str(call_id),)
        if call_id
        else (Booking.starts_at >= begin, Booking.starts_at < begin + timedelta(days=days))
    )
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        rows = list(
            await s.scalars(select(Booking).where(*which).order_by(Booking.starts_at).limit(1000))
        )
    return [booking_out(b) for b in rows]


@router.post("/bookings/{booking_id}/cancel")
async def cancel_booking(
    booking_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> dict[str, str]:
    """Cancel from the dashboard. A booking that is also a Google Calendar event is removed
    there too, so the calendar never shows a slot as taken that is free."""
    event_id: str | None = None
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        b = await s.get(Booking, booking_id, with_for_update=True)
        if b is None:
            raise AppError(404, "not_found", "Booking not found.")
        if b.status != "cancelled" and b.external_provider == "google_calendar":
            event_id = b.external_id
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
        result = {"status": b.status}
    if event_id:
        result["calendar"] = await _remove_calendar_event(
            sm, ctx.organization_id, settings, event_id
        )
    return result


async def _remove_calendar_event(sm: Any, org: uuid.UUID, settings: Any, event_id: str) -> str:
    from voice_platform.integrations.resolve import active_integrations, google_client_for
    from voice_platform.shared.logging import get_logger

    client = google_client_for(
        sm,
        org,
        await active_integrations(sm, org),
        app=settings,
        box=SecretBox.from_settings(settings),
    )
    if client is None:
        return "not_connected"
    try:
        await client.delete_event(event_id)
    except Exception as exc:  # the booking stays cancelled; the owner is told
        get_logger(__name__).warning("booking.calendar_delete_failed", error=type(exc).__name__)
        return "not_removed"
    return "removed"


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
