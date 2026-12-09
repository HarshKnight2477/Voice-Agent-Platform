"""Creating calls, and loading what a worker needs to run one."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.agents.models import Agent, AgentVersion
from voice_platform.calls.models import Call, OpenCall
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.telephony.models import PhoneNumber
from voice_platform.usage.limits import Limits, limits_for, line_free, month_usage


class CallSetupError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def room_name_for(call_id: uuid.UUID) -> str:
    # Opaque: LiveKit logs room names, so no names or phone numbers here.
    return f"call-{call_id.hex}"


async def check_allowance(s: AsyncSession, organization_id: uuid.UUID, defaults: Limits) -> None:
    """Refuse something the business starts itself once the month is used up."""
    usage = await month_usage(s, organization_id, defaults)
    if usage.used_up:
        raise CallSetupError(
            "allowance_used_up",
            "This month's allowance is used up. Outgoing calls, test calls and tests work again "
            f"on {usage.next_month.day} {usage.next_month:%B}. Incoming calls are still answered.",
            402,
        )


async def _open(s: AsyncSession, call: Call, defaults: Limits) -> None:
    """Record a call the business starts, if it may start one now."""
    await check_allowance(s, call.organization_id, defaults)
    limits = await limits_for(s, call.organization_id, defaults)
    if not await line_free(s, call.organization_id, limits):
        raise CallSetupError(
            "lines_busy",
            f"All lines are in use (you can have {limits.calls_at_once} calls at the same "
            "time). Try again when a call ends.",
            409,
        )
    s.add(call)
    s.add(OpenCall(call_id=call.id, organization_id=call.organization_id))
    await s.flush()


async def create_test_call(
    s: AsyncSession,
    *,
    organization_id: uuid.UUID,
    agent_id: uuid.UUID,
    version_id: uuid.UUID | None,
    user_id: uuid.UUID,
    defaults: Limits,
) -> tuple[Call, AgentVersion]:
    agent = await s.scalar(select(Agent).where(Agent.id == agent_id, Agent.status == "active"))
    if agent is None:
        raise CallSetupError("not_found", "Agent not found.", 404)
    stmt = select(AgentVersion).where(AgentVersion.agent_id == agent_id)
    stmt = (
        stmt.where(AgentVersion.id == version_id)
        if version_id
        else stmt.order_by(AgentVersion.number.desc()).limit(1)
    )
    version = await s.scalar(stmt)
    if version is None:
        raise CallSetupError(
            "no_version",
            "Save a version of this agent before testing it."
            if version_id is None
            else "Version not found.",
            409 if version_id is None else 404,
        )
    call_id = uuid.uuid4()
    call = Call(
        id=call_id,
        organization_id=organization_id,
        agent_id=agent_id,
        agent_version_id=version.id,
        direction="test",
        channel="web",
        room_name=room_name_for(call_id),
        created_by_user_id=user_id,
    )
    await _open(s, call, defaults)
    return call, version


def dispatch_metadata(call: Call) -> dict[str, Any]:
    return {
        "call_id": str(call.id),
        "organization_id": str(call.organization_id),
        "agent_version_id": str(call.agent_version_id),
    }


@dataclass(frozen=True)
class LoadedCall:
    call_id: uuid.UUID
    organization_id: uuid.UUID
    agent_id: uuid.UUID
    agent_version_id: uuid.UUID
    agent_name: str
    config: AgentConfig
    direction: str = "test"
    channel: str = "web"
    to_number: str | None = None
    outbound_trunk_id: str | None = None


def _turn_away(call: Call) -> None:
    """No free line. Kept in the call history, so the business sees the calls it missed."""
    call.status, call.end_reason = "failed", "all_lines_busy"
    call.ended_at = datetime.now(UTC)


def _lines_busy() -> CallSetupError:
    return CallSetupError("lines_busy", "all of the business's lines are in use", 409)


async def load_call(
    sm: async_sessionmaker[AsyncSession], metadata: dict[str, Any], defaults: Limits
) -> LoadedCall:
    """Worker side: resolve dispatch metadata to a call and its pinned agent version.
    Every id is re-checked against the database inside the organization's context, so a
    mismatched or forged combination finds nothing."""
    try:
        call_id = uuid.UUID(str(metadata["call_id"]))
        org_id = uuid.UUID(str(metadata["organization_id"]))
        version_id = uuid.UUID(str(metadata["agent_version_id"]))
    except (KeyError, ValueError) as exc:
        raise CallSetupError("bad_metadata", "dispatch metadata is incomplete") from exc
    async with tenant_transaction(sm, org_id=org_id, user_id=None) as s:
        row = (
            await s.execute(
                select(Call, AgentVersion, Agent, PhoneNumber.livekit_outbound_trunk_id)
                .join(AgentVersion, AgentVersion.id == Call.agent_version_id)
                .join(Agent, Agent.id == Call.agent_id)
                .outerjoin(PhoneNumber, PhoneNumber.id == Call.phone_number_id)
                .where(
                    Call.id == call_id,
                    Call.agent_version_id == version_id,
                    Call.status == "created",
                )
            )
        ).first()
        if row is None:
            raise CallSetupError("not_found", "call not found or already started", 404)
        call, version, agent, outbound_trunk_id = row
        # Checked again: a test call's link can be opened minutes after it was made.
        limits = await limits_for(s, org_id, defaults)
        free = await line_free(s, org_id, limits, besides=call_id, reserved=False)
        if free:
            await s.merge(
                OpenCall(call_id=call_id, organization_id=org_id, running_at=datetime.now(UTC))
            )
        else:
            _turn_away(call)
            await s.execute(delete(OpenCall).where(OpenCall.call_id == call_id))
    if not free:
        raise _lines_busy()
    return _loaded(call, version, agent, outbound_trunk_id)


def _loaded(
    call: Call, version: AgentVersion, agent: Agent, outbound_trunk_id: str | None = None
) -> LoadedCall:
    return LoadedCall(
        call_id=call.id,
        organization_id=call.organization_id,
        agent_id=agent.id,
        agent_version_id=version.id,
        agent_name=agent.name,
        config=AgentConfig.model_validate(version.snapshot["config"]),
        direction=call.direction,
        channel=call.channel,
        to_number=call.to_number,
        outbound_trunk_id=outbound_trunk_id,
    )


def is_inbound_dispatch(metadata: dict[str, Any]) -> bool:
    return "phone_number_id" in metadata


async def create_inbound_call(
    sm: async_sessionmaker[AsyncSession],
    metadata: dict[str, Any],
    *,
    room_name: str,
    from_number: str | None,
    to_number: str | None,
    defaults: Limits,
) -> LoadedCall:
    """Worker side, for a phone call to a business number: number -> agent -> the agent's
    published version, resolved now, so reassigning a number or publishing a new version
    takes effect on the next call without touching the media server."""
    try:
        number_id = uuid.UUID(str(metadata["phone_number_id"]))
        org_id = uuid.UUID(str(metadata["organization_id"]))
    except (KeyError, ValueError) as exc:
        raise CallSetupError("bad_metadata", "dispatch metadata is incomplete") from exc
    async with tenant_transaction(sm, org_id=org_id, user_id=None) as s:
        number = await s.scalar(
            select(PhoneNumber).where(PhoneNumber.id == number_id, PhoneNumber.deleted_at.is_(None))
        )
        if number is None:
            raise CallSetupError("not_found", "number is not connected", 404)
        if number.agent_id is None:
            raise CallSetupError("no_agent", "no agent is assigned to this number", 409)
        row = (
            await s.execute(
                select(Agent, AgentVersion)
                .join(AgentVersion, AgentVersion.id == Agent.published_version_id)
                .where(Agent.id == number.agent_id, Agent.status == "active")
            )
        ).first()
        if row is None:
            raise CallSetupError(
                "not_published", "the assigned agent has no published version", 409
            )
        agent, version = row
        call_id = uuid.uuid4()
        call = Call(
            id=call_id,
            organization_id=org_id,
            agent_id=agent.id,
            agent_version_id=version.id,
            direction="inbound",
            channel="phone",
            from_number=(from_number or None) and from_number[:32],
            to_number=(to_number or number.e164)[:32],
            room_name=room_name[:128],
            phone_number_id=number.id,
        )
        s.add(call)
        free = await line_free(s, org_id, await limits_for(s, org_id, defaults))
        if free:
            s.add(OpenCall(call_id=call_id, organization_id=org_id, running_at=datetime.now(UTC)))
        else:
            _turn_away(call)
    if not free:
        raise _lines_busy()
    return _loaded(call, version, agent)


# ---------------------------------------------------------------- outgoing calls

# A conservative default calling window. Indian rules (TRAI's commercial-communication
# regulations, DND/DLT) and carriers' own terms decide what is allowed for each business;
# the window here only stops the platform from ringing people at night.
CALLING_WINDOW = (time(9, 0), time(21, 0))


def within_calling_window(now: datetime, timezone: str) -> bool:
    local = now.astimezone(ZoneInfo(timezone)).time()
    start, end = CALLING_WINDOW
    return start <= local < end


async def create_outbound_call(
    s: AsyncSession,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    phone_number_id: uuid.UUID,
    to: str,
    agent_id: uuid.UUID | None,
    now: datetime,
    timezone: str,
    defaults: Limits,
) -> Call:
    """API side: validate and record an outgoing call. The worker dials it."""
    number = await s.scalar(
        select(PhoneNumber).where(
            PhoneNumber.id == phone_number_id, PhoneNumber.deleted_at.is_(None)
        )
    )
    if number is None:
        raise CallSetupError("not_found", "Phone number not found.", 404)
    if number.status != "active" or not number.livekit_outbound_trunk_id:
        raise CallSetupError(
            "outbound_not_set_up",
            "This number can't place calls yet. Add the carrier's outbound SIP address first.",
            409,
        )
    if to == number.e164:
        raise CallSetupError("invalid_number", "A number can't call itself.", 422)
    if not within_calling_window(now, timezone):
        start, end = CALLING_WINDOW
        raise CallSetupError(
            "outside_calling_hours",
            f"Outgoing calls are allowed between {start:%H:%M} and {end:%H:%M} "
            "in your business's time zone.",
            409,
        )
    agent_id = agent_id or number.agent_id
    if agent_id is None:
        raise CallSetupError("no_agent", "Choose an agent to make the call.", 422)
    row = (
        await s.execute(
            select(Agent, AgentVersion)
            .join(AgentVersion, AgentVersion.id == Agent.published_version_id)
            .where(Agent.id == agent_id, Agent.status == "active")
        )
    ).first()
    if row is None:
        raise CallSetupError("not_published", "Publish the agent before it makes calls.", 409)
    agent, version = row
    call_id = uuid.uuid4()
    call = Call(
        id=call_id,
        organization_id=organization_id,
        agent_id=agent.id,
        agent_version_id=version.id,
        direction="outbound",
        channel="phone",
        from_number=number.e164,
        to_number=to,
        room_name=room_name_for(call_id),
        phone_number_id=number.id,
        created_by_user_id=user_id,
    )
    await _open(s, call, defaults)
    return call
