"""/api/v1/carriers and /api/v1/phone-numbers: bring your own carrier and business numbers,
and route each number to an agent."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from voice_platform.api.calls import Telephony
from voice_platform.api.dependencies import AppSettings, AuthContext, Meta, SessionMaker, require
from voice_platform.api.errors import AppError
from voice_platform.api.pagination import (
    DEFAULT_LIMIT,
    Cursor,
    Limit,
    Page,
    apply_keyset,
    encode_cursor,
)
from voice_platform.audit.models import AuditLog
from voice_platform.identity.service import RequestMeta
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.shared.crypto import SecretBox
from voice_platform.telephony import service
from voice_platform.telephony.models import Carrier, PhoneNumber
from voice_platform.tenancy.permissions import Permission

router = APIRouter(prefix="/api/v1", tags=["telephony"])

CarrierProvider = Literal[
    "vobiz", "plivo", "exotel", "twilio", "telnyx", "pbx", "softphone", "other"
]


def _err(exc: service.TelephonySetupError) -> AppError:
    return AppError(exc.status, exc.code, exc.message)


def _audit(
    s: AsyncSession,
    ctx: AuthContext,
    meta: RequestMeta,
    action: str,
    target_type: str,
    target: uuid.UUID,
    details: dict[str, Any] | None = None,
) -> None:
    s.add(
        AuditLog(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            action=action,
            target_type=target_type,
            target_id=str(target),
            ip_address=meta.ip,
            request_id=meta.request_id,
            details=details or {},
        )
    )


# ---------------------------------------------------------------- schemas


class CarrierCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    provider: CarrierProvider = "other"
    auth_username: str | None = Field(default=None, min_length=1, max_length=100)
    auth_password: str | None = Field(default=None, min_length=8, max_length=200)
    allowed_addresses: list[str] = Field(default_factory=list, max_length=20)
    outbound_address: str | None = Field(
        default=None, max_length=255, description="Carrier SIP host for outgoing calls."
    )
    outbound_username: str | None = Field(default=None, min_length=1, max_length=100)
    outbound_password: str | None = Field(default=None, min_length=8, max_length=200)


class CarrierUpdate(BaseModel):
    """Only the fields you send change. Send "" for a password to remove it."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    auth_username: str | None = Field(default=None, max_length=100)
    auth_password: str | None = Field(default=None, max_length=200)
    allowed_addresses: list[str] | None = Field(default=None, max_length=20)
    outbound_address: str | None = Field(default=None, max_length=255)
    outbound_username: str | None = Field(default=None, max_length=100)
    outbound_password: str | None = Field(default=None, max_length=200)


class CarrierOut(BaseModel):
    id: uuid.UUID
    name: str
    provider: str
    auth_username: str | None
    has_password: bool  # the password itself is never returned
    allowed_addresses: list[str]
    outbound_address: str | None
    created_at: datetime


class NumberCreate(BaseModel):
    carrier_id: uuid.UUID
    e164: str = Field(min_length=8, max_length=24, examples=["+919800000000"])
    label: str = Field(default="", max_length=100)
    agent_id: uuid.UUID | None = None


class NumberUpdate(BaseModel):
    """Send agent_id: null to unassign. Fields left out are unchanged."""

    agent_id: uuid.UUID | None = None
    label: str | None = Field(default=None, max_length=100)


class NumberOut(BaseModel):
    id: uuid.UUID
    carrier_id: uuid.UUID
    e164: str
    label: str
    agent_id: uuid.UUID | None
    status: str
    can_call_out: bool
    last_error: str | None
    created_at: datetime
    updated_at: datetime


def _carrier_out(c: Carrier) -> CarrierOut:
    return CarrierOut(
        id=c.id,
        name=c.name,
        provider=c.provider,
        auth_username=c.auth_username,
        has_password=c.auth_password_encrypted is not None,
        allowed_addresses=list(c.allowed_addresses or []),
        outbound_address=c.outbound_address,
        created_at=c.created_at,
    )


def _number_out(n: PhoneNumber) -> NumberOut:
    return NumberOut(
        id=n.id,
        carrier_id=n.carrier_id,
        e164=n.e164,
        label=n.label,
        agent_id=n.agent_id,
        status=n.status,
        can_call_out=n.livekit_outbound_trunk_id is not None,
        last_error=n.last_error,
        created_at=n.created_at,
        updated_at=n.updated_at,
    )


# ---------------------------------------------------------------- carriers


@router.post("/carriers", status_code=status.HTTP_201_CREATED)
async def create_carrier(
    body: CarrierCreate,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_MANAGE),
) -> CarrierOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            carrier = await service.create_carrier(
                s,
                SecretBox.from_settings(settings),
                org_id=ctx.organization_id,
                name=body.name,
                provider=body.provider,
                auth_username=body.auth_username,
                auth_password=body.auth_password,
                allowed_addresses=body.allowed_addresses,
                outbound_address=body.outbound_address,
                outbound_username=body.outbound_username,
                outbound_password=body.outbound_password,
            )
        except service.TelephonySetupError as exc:
            raise _err(exc) from None
        _audit(s, ctx, meta, "carrier.created", "carrier", carrier.id, {"provider": body.provider})
        return _carrier_out(carrier)


class PhoneSetupOut(BaseModel):
    sip_address: str | None = Field(
        description="Where phone providers send calls (host:port). None: this server can't be "
        "reached from the phone network yet"
    )


@router.get("/phone-setup")
async def phone_setup(
    settings: AppSettings, ctx: AuthContext = require(Permission.PHONE_NUMBERS_READ)
) -> PhoneSetupOut:
    del ctx
    return PhoneSetupOut(sip_address=settings.sip_public_address.strip() or None)


@router.get("/carriers")
async def list_carriers(
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_READ),
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Page[CarrierOut]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        stmt = select(Carrier).where(Carrier.deleted_at.is_(None))
        rows = list(
            await s.scalars(apply_keyset(stmt, Carrier.created_at, Carrier.id, cursor, limit))
        )
    page = rows[:limit]
    return Page(
        data=[_carrier_out(c) for c in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None,
    )


@router.patch("/carriers/{carrier_id}")
async def update_carrier(
    carrier_id: uuid.UUID,
    body: CarrierUpdate,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    telephony: Telephony,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_MANAGE),
) -> CarrierOut:
    """Updates the carrier and re-sends its numbers to the media server. A number that
    fails shows status "error" (retry it with POST /phone-numbers/{id}/retry)."""
    changes = body.model_dump(exclude_unset=True)
    for key in ("auth_password", "outbound_password"):
        if changes.get(key) and len(changes[key]) < 8:
            raise AppError(422, "weak_password", "SIP passwords need at least 8 characters.")
    try:
        carrier, numbers = await service.update_carrier(
            sm,
            telephony,
            SecretBox.from_settings(settings),
            org_id=ctx.organization_id,
            user_id=ctx.user_id,
            carrier_id=carrier_id,
            changes=changes,
        )
    except service.TelephonySetupError as exc:
        raise _err(exc) from None
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        _audit(
            s,
            ctx,
            meta,
            "carrier.updated",
            "carrier",
            carrier_id,
            {"fields": sorted(changes), "numbers_updated": len(numbers)},
        )
    return _carrier_out(carrier)


@router.delete("/carriers/{carrier_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_carrier(
    carrier_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_MANAGE),
) -> None:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await service.delete_carrier(s, carrier_id)
        except service.TelephonySetupError as exc:
            raise _err(exc) from None
        _audit(s, ctx, meta, "carrier.deleted", "carrier", carrier_id)


# ---------------------------------------------------------------- phone numbers


@router.post("/phone-numbers", status_code=status.HTTP_201_CREATED)
async def add_number(
    body: NumberCreate,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    telephony: Telephony,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_MANAGE),
) -> NumberOut:
    try:
        number = await service.add_number(
            sm,
            telephony,
            SecretBox.from_settings(settings),
            org_id=ctx.organization_id,
            user_id=ctx.user_id,
            carrier_id=body.carrier_id,
            e164=body.e164,
            label=body.label,
            agent_id=body.agent_id,
        )
    except service.TelephonySetupError as exc:
        raise _err(exc) from None
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        _audit(
            s,
            ctx,
            meta,
            "phone_number.added",
            "phone_number",
            number.id,
            {"number": number.masked, "status": number.status},
        )
    return _number_out(number)


@router.get("/phone-numbers")
async def list_numbers(
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_READ),
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Page[NumberOut]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        stmt = select(PhoneNumber).where(PhoneNumber.deleted_at.is_(None))
        rows = list(
            await s.scalars(
                apply_keyset(stmt, PhoneNumber.created_at, PhoneNumber.id, cursor, limit)
            )
        )
    page = rows[:limit]
    return Page(
        data=[_number_out(n) for n in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None,
    )


@router.get("/phone-numbers/{number_id}")
async def get_number(
    number_id: uuid.UUID,
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_READ),
) -> NumberOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            return _number_out(await service.get_number(s, number_id))
        except service.TelephonySetupError as exc:
            raise _err(exc) from None


@router.patch("/phone-numbers/{number_id}")
async def update_number(
    number_id: uuid.UUID,
    body: NumberUpdate,
    sm: SessionMaker,
    meta: Meta,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_MANAGE),
) -> NumberOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            if "agent_id" in body.model_fields_set:
                n = await service.assign_agent(s, number_id, body.agent_id)
                _audit(
                    s,
                    ctx,
                    meta,
                    "phone_number.routed",
                    "phone_number",
                    number_id,
                    {"agent_id": str(body.agent_id) if body.agent_id else None},
                )
            else:
                n = await service.get_number(s, number_id, lock=True)
        except service.TelephonySetupError as exc:
            raise _err(exc) from None
        if body.label is not None:
            n.label = body.label
            await s.flush()
            await s.refresh(n)
        return _number_out(n)


@router.post("/phone-numbers/{number_id}/retry")
async def retry_number(
    number_id: uuid.UUID,
    sm: SessionMaker,
    settings: AppSettings,
    telephony: Telephony,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_MANAGE),
) -> NumberOut:
    """Re-send a number's routing to the media server (after a status of 'error')."""
    try:
        n = await service.retry_provisioning(
            sm,
            telephony,
            SecretBox.from_settings(settings),
            org_id=ctx.organization_id,
            user_id=ctx.user_id,
            number_id=number_id,
        )
    except service.TelephonySetupError as exc:
        raise _err(exc) from None
    return _number_out(n)


@router.delete("/phone-numbers/{number_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_number(
    number_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    telephony: Telephony,
    ctx: AuthContext = require(Permission.PHONE_NUMBERS_MANAGE),
) -> None:
    try:
        await service.remove_number(
            sm, telephony, org_id=ctx.organization_id, user_id=ctx.user_id, number_id=number_id
        )
    except service.TelephonySetupError as exc:
        raise _err(exc) from None
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        _audit(s, ctx, meta, "phone_number.removed", "phone_number", number_id)
