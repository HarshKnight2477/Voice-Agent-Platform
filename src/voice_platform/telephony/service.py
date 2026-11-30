"""Carriers and phone numbers: add, list, route to an agent, remove.

Database rows are the source of truth for routing (number -> organization -> agent ->
published version). The media server only learns "calls for this number go to the agent
worker, with this phone_number_id"; which agent answers is decided at call time, so
reassigning a number is a database update, not a media-server change.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agents.models import Agent
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.shared.crypto import SecretBox
from voice_platform.shared.logging import get_logger
from voice_platform.telephony.models import Carrier, PhoneNumber
from voice_platform.telephony.ports import (
    InboundNumberSpec,
    InboundRouting,
    OutboundTrunkSpec,
    TelephonyError,
    TelephonyProvider,
)

log = get_logger(__name__)

E164 = re.compile(r"^\+[1-9]\d{6,14}$")
_CIDR = re.compile(r"^(\d{1,3}\.){3}\d{1,3}(/\d{1,2})?$")
_SIP_HOST = re.compile(r"^[A-Za-z0-9.-]{1,200}(:\d{2,5})?$")


class TelephonySetupError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def normalize_e164(raw: str) -> str:
    """Accepts '+91 98000 00000', '+91-98000-00000', etc. Requires the country code."""
    digits = re.sub(r"[\s\-().]", "", raw)
    if not E164.match(digits):
        raise TelephonySetupError(
            "invalid_number", "Use the full international format, for example +919800000000.", 422
        )
    return digits


def validate_addresses(addresses: list[str]) -> list[str]:
    for a in addresses:
        if not _CIDR.match(a):
            raise TelephonySetupError(
                "invalid_address", f"'{a}' is not an IP address or CIDR block.", 422
            )
    return addresses


def _now() -> datetime:
    return datetime.now(UTC)


async def create_carrier(
    s: AsyncSession,
    box: SecretBox,
    *,
    org_id: uuid.UUID,
    name: str,
    provider: str,
    auth_username: str | None,
    auth_password: str | None,
    allowed_addresses: list[str],
    outbound_address: str | None = None,
    outbound_username: str | None = None,
    outbound_password: str | None = None,
) -> Carrier:
    if not (auth_username and auth_password) and not allowed_addresses:
        raise TelephonySetupError(
            "carrier_unsecured",
            "Add a SIP username and password, or the carrier's IP addresses, so only your "
            "carrier can send calls to your agent.",
            422,
        )
    if outbound_address is not None and not _SIP_HOST.match(outbound_address):
        raise TelephonySetupError(
            "invalid_address", "Outbound address must be a SIP host, e.g. sip.example.in:5060.", 422
        )
    carrier = Carrier(
        organization_id=org_id,
        outbound_address=outbound_address,
        outbound_username=outbound_username,
        outbound_password_encrypted=box.encrypt(outbound_password) if outbound_password else None,
        name=name,
        provider=provider,
        auth_username=auth_username,
        auth_password_encrypted=box.encrypt(auth_password) if auth_password else None,
        allowed_addresses=validate_addresses(allowed_addresses),
    )
    s.add(carrier)
    await s.flush()
    await s.refresh(carrier)
    return carrier


def _spec(number: PhoneNumber, carrier: Carrier, box: SecretBox) -> InboundNumberSpec:
    return InboundNumberSpec(
        e164=number.e164,
        name=f"org-{number.organization_id.hex[:8]}-{number.id.hex[:8]}",  # no business names
        dispatch_metadata={
            "phone_number_id": str(number.id),
            "organization_id": str(number.organization_id),
        },
        auth_username=carrier.auth_username,
        auth_password=box.decrypt(carrier.auth_password_encrypted)
        if carrier.auth_password_encrypted
        else None,
        allowed_addresses=list(carrier.allowed_addresses or []),
    )


def _outbound_spec(
    number: PhoneNumber, carrier: Carrier, box: SecretBox
) -> OutboundTrunkSpec | None:
    if not carrier.outbound_address:
        return None
    # Outbound credentials default to the inbound ones (many carriers use one SIP account).
    username = carrier.outbound_username or carrier.auth_username
    encrypted = carrier.outbound_password_encrypted or carrier.auth_password_encrypted
    return OutboundTrunkSpec(
        e164=number.e164,
        name=f"org-{number.organization_id.hex[:8]}-{number.id.hex[:8]}-out",
        address=carrier.outbound_address,
        auth_username=username,
        auth_password=box.decrypt(encrypted) if encrypted else None,
    )


@dataclass(frozen=True)
class _Plan:
    inbound: InboundNumberSpec
    existing_inbound: InboundRouting | None
    outbound: OutboundTrunkSpec | None
    existing_outbound: str | None


def _plan(number: PhoneNumber, carrier: Carrier, box: SecretBox) -> _Plan:
    existing = (
        InboundRouting(number.livekit_trunk_id, number.livekit_dispatch_rule_id)
        if number.livekit_trunk_id and number.livekit_dispatch_rule_id
        else None
    )
    return _Plan(
        _spec(number, carrier, box),
        existing,
        _outbound_spec(number, carrier, box),
        number.livekit_outbound_trunk_id,
    )


async def add_number(
    sm: async_sessionmaker[AsyncSession],
    telephony: TelephonyProvider,
    box: SecretBox,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    carrier_id: uuid.UUID,
    e164: str,
    label: str,
    agent_id: uuid.UUID | None,
) -> PhoneNumber:
    e164 = normalize_e164(e164)
    # 1. Record it (status provisioning) so a failure part-way is visible and retryable.
    try:
        async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
            carrier = await s.scalar(
                select(Carrier).where(Carrier.id == carrier_id, Carrier.deleted_at.is_(None))
            )
            if carrier is None:
                raise TelephonySetupError("not_found", "Carrier not found.", 404)
            if agent_id is not None:
                await _require_agent(s, agent_id)
            number = PhoneNumber(
                organization_id=org_id,
                carrier_id=carrier_id,
                e164=e164,
                label=label,
                agent_id=agent_id,
            )
            s.add(number)
            await s.flush()
            await s.refresh(number)
            plan = _plan(number, carrier, box)
    except IntegrityError:
        raise TelephonySetupError(
            "number_in_use", "That number is already connected on this platform.", 409
        ) from None
    # 2. Tell the media server, outside the database transaction.
    return await _provision(sm, telephony, org_id, user_id, number.id, plan)


async def _provision(
    sm: async_sessionmaker[AsyncSession],
    telephony: TelephonyProvider,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    number_id: uuid.UUID,
    plan: _Plan,
) -> PhoneNumber:
    routing: InboundRouting | None = plan.existing_inbound
    outbound_id: str | None = plan.existing_outbound
    error: str | None = None
    try:
        routing = await telephony.provision_inbound_number(plan.inbound, plan.existing_inbound)
        if plan.outbound is not None:
            outbound_id = await telephony.provision_outbound_trunk(
                plan.outbound, plan.existing_outbound
            )
    except TelephonyError as exc:
        error = str(exc)
        log.error("telephony.provision_failed", phone_number_id=str(number_id), error=error)
    async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
        number = await s.get(PhoneNumber, number_id, with_for_update=True)
        assert number is not None
        if routing is not None:
            number.livekit_trunk_id = routing.trunk_id
            number.livekit_dispatch_rule_id = routing.dispatch_rule_id
        number.livekit_outbound_trunk_id = outbound_id
        number.status = "error" if error else "active"
        number.last_error = error[:300] if error else None
        await s.flush()
        await s.refresh(number)
        return number


async def _require_agent(s: AsyncSession, agent_id: uuid.UUID) -> Agent:
    agent = await s.scalar(select(Agent).where(Agent.id == agent_id, Agent.status == "active"))
    if agent is None:  # also another organization's agent: RLS hides it
        raise TelephonySetupError("agent_not_found", "Agent not found.", 404)
    return agent


async def get_number(s: AsyncSession, number_id: uuid.UUID, *, lock: bool = False) -> PhoneNumber:
    stmt = select(PhoneNumber).where(PhoneNumber.id == number_id, PhoneNumber.deleted_at.is_(None))
    number = await s.scalar(stmt.with_for_update() if lock else stmt)
    if number is None:
        raise TelephonySetupError("not_found", "Phone number not found.", 404)
    return number


async def assign_agent(
    s: AsyncSession, number_id: uuid.UUID, agent_id: uuid.UUID | None
) -> PhoneNumber:
    number = await get_number(s, number_id, lock=True)
    if agent_id is not None:
        await _require_agent(s, agent_id)
    number.agent_id = agent_id
    await s.flush()
    await s.refresh(number)
    return number


async def retry_provisioning(
    sm: async_sessionmaker[AsyncSession],
    telephony: TelephonyProvider,
    box: SecretBox,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    number_id: uuid.UUID,
) -> PhoneNumber:
    async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
        number = await s.scalar(
            select(PhoneNumber).where(PhoneNumber.id == number_id, PhoneNumber.deleted_at.is_(None))
        )
        if number is None:
            raise TelephonySetupError("not_found", "Phone number not found.", 404)
        carrier = await s.get(Carrier, number.carrier_id)
        assert carrier is not None
        plan = _plan(number, carrier, box)
    return await _provision(sm, telephony, org_id, user_id, number_id, plan)


async def remove_number(
    sm: async_sessionmaker[AsyncSession],
    telephony: TelephonyProvider,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    number_id: uuid.UUID,
) -> None:
    async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
        number = await s.scalar(
            select(PhoneNumber).where(PhoneNumber.id == number_id, PhoneNumber.deleted_at.is_(None))
        )
        if number is None:
            raise TelephonySetupError("not_found", "Phone number not found.", 404)
        routing = (
            InboundRouting(number.livekit_trunk_id, number.livekit_dispatch_rule_id)
            if number.livekit_trunk_id and number.livekit_dispatch_rule_id
            else None
        )
        outbound_id = number.livekit_outbound_trunk_id
    try:
        if routing is not None:
            await telephony.deprovision_inbound_number(routing)
        if outbound_id:
            await telephony.deprovision_outbound_trunk(outbound_id)
    except TelephonyError as exc:
        raise TelephonySetupError(
            "media_server_error", "Couldn't disconnect the number right now. Try again.", 502
        ) from exc
    async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
        number = await s.get(PhoneNumber, number_id, with_for_update=True)
        assert number is not None
        number.deleted_at = _now()
        number.agent_id = None


async def update_carrier(
    sm: async_sessionmaker[AsyncSession],
    telephony: TelephonyProvider,
    box: SecretBox,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    carrier_id: uuid.UUID,
    changes: dict[str, Any],
) -> tuple[Carrier, list[PhoneNumber]]:
    """Change a carrier's settings, then re-send every number on it to the media server so
    the new credentials or addresses take effect. Fields absent from `changes` are kept;
    passwords are replaced only when given (send an empty string to remove one)."""
    async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
        carrier = await s.scalar(
            select(Carrier)
            .where(Carrier.id == carrier_id, Carrier.deleted_at.is_(None))
            .with_for_update()
        )
        if carrier is None:
            raise TelephonySetupError("not_found", "Carrier not found.", 404)
        if "name" in changes:
            carrier.name = changes["name"]
        if "auth_username" in changes:
            carrier.auth_username = changes["auth_username"] or None
        if "auth_password" in changes:
            pw = changes["auth_password"]
            carrier.auth_password_encrypted = box.encrypt(pw) if pw else None
        if "allowed_addresses" in changes:
            carrier.allowed_addresses = validate_addresses(list(changes["allowed_addresses"]))
        if "outbound_address" in changes:
            addr = changes["outbound_address"] or None
            if addr is not None and not _SIP_HOST.match(addr):
                raise TelephonySetupError(
                    "invalid_address",
                    "Outbound address must be a SIP host, e.g. sip.example.in:5060.",
                    422,
                )
            carrier.outbound_address = addr
        if "outbound_username" in changes:
            carrier.outbound_username = changes["outbound_username"] or None
        if "outbound_password" in changes:
            pw = changes["outbound_password"]
            carrier.outbound_password_encrypted = box.encrypt(pw) if pw else None
        secured = (carrier.auth_username and carrier.auth_password_encrypted) or (
            carrier.allowed_addresses
        )
        if not secured:
            raise TelephonySetupError(
                "carrier_unsecured",
                "Keep a SIP username and password, or the carrier's IP addresses.",
                422,
            )
        await s.flush()
        await s.refresh(carrier)
        number_ids = list(
            await s.scalars(
                select(PhoneNumber.id).where(
                    PhoneNumber.carrier_id == carrier_id, PhoneNumber.deleted_at.is_(None)
                )
            )
        )
    updated = []
    for nid in number_ids:
        updated.append(
            await retry_provisioning(
                sm, telephony, box, org_id=org_id, user_id=user_id, number_id=nid
            )
        )
        if carrier.outbound_address is None and updated[-1].livekit_outbound_trunk_id:
            # Outbound calling was switched off: remove the route.
            await _drop_outbound(sm, telephony, org_id, user_id, updated[-1])
    return carrier, updated


async def _drop_outbound(
    sm: async_sessionmaker[AsyncSession],
    telephony: TelephonyProvider,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    number: PhoneNumber,
) -> None:
    trunk_id = number.livekit_outbound_trunk_id
    assert trunk_id is not None
    await telephony.deprovision_outbound_trunk(trunk_id)
    async with tenant_transaction(sm, org_id=org_id, user_id=user_id) as s:
        row = await s.get(PhoneNumber, number.id, with_for_update=True)
        assert row is not None
        row.livekit_outbound_trunk_id = None
    number.livekit_outbound_trunk_id = None


async def delete_carrier(s: AsyncSession, carrier_id: uuid.UUID) -> None:
    carrier = await s.scalar(
        select(Carrier)
        .where(Carrier.id == carrier_id, Carrier.deleted_at.is_(None))
        .with_for_update()
    )
    if carrier is None:
        raise TelephonySetupError("not_found", "Carrier not found.", 404)
    in_use = await s.scalar(
        select(PhoneNumber.id)
        .where(PhoneNumber.carrier_id == carrier_id, PhoneNumber.deleted_at.is_(None))
        .limit(1)
    )
    if in_use is not None:
        raise TelephonySetupError(
            "carrier_in_use", "Remove this carrier's phone numbers first.", 409
        )
    carrier.deleted_at = _now()
    carrier.auth_password_encrypted = None  # don't keep secrets for a deleted carrier
    carrier.outbound_password_encrypted = None
