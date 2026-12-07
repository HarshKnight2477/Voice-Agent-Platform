"""The TelephonyProvider port.

The rest of the platform talks in calls, phone numbers and carriers; only the adapter
(providers/telephony/livekit_provider.py) knows LiveKit's trunks, dispatch rules and rooms.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol


@dataclass(frozen=True)
class WebJoin:
    """Everything a browser needs to join a test call."""

    server_url: str
    token: str
    room: str
    expires_at: datetime


@dataclass(frozen=True)
class InboundNumberSpec:
    """What the media server needs to accept calls for one business number."""

    e164: str
    name: str
    dispatch_metadata: dict[str, Any]
    auth_username: str | None = None
    auth_password: str | None = None  # plaintext only in memory, on the way to the server
    allowed_addresses: list[str] = field(default_factory=list)
    max_call_seconds: int = 3600


@dataclass(frozen=True)
class InboundRouting:
    trunk_id: str
    dispatch_rule_id: str


@dataclass(frozen=True)
class OutboundTrunkSpec:
    """How to place calls from one business number through its carrier."""

    e164: str  # caller ID shown to the person called
    name: str
    address: str  # carrier's SIP host[:port]
    auth_username: str | None = None
    auth_password: str | None = None


@dataclass(frozen=True)
class RecordingInfo:
    status: str  # recording | processing | ready | failed
    duration_seconds: float | None = None
    size_bytes: int | None = None
    error: str | None = None


class TelephonyError(Exception):
    """The media server rejected or failed a telephony change. Message is safe to log."""


class CallNotAnswered(TelephonyError):
    """An outgoing call or transfer didn't connect. `reason` is busy | no_answer | failed."""

    def __init__(self, reason: str, sip_status: int | None = None) -> None:
        super().__init__(f"call not answered: {reason} ({sip_status})")
        self.reason = reason
        self.sip_status = sip_status


class TelephonyProvider(Protocol):
    name: str

    def issue_web_join(
        self,
        *,
        room: str,
        participant_identity: str,
        dispatch_metadata: dict[str, Any],
        ttl: timedelta,
    ) -> WebJoin:
        """A short-lived credential to join `room`; joining starts the agent for that room."""
        ...

    async def check_reachable(self) -> None:
        """Raise if the media server can't be reached with the configured credentials."""
        ...

    async def active_rooms(self) -> set[str]:
        """Names of the rooms that exist right now (a call in progress always has one)."""
        ...

    async def provision_inbound_number(
        self, spec: InboundNumberSpec, existing: InboundRouting | None = None
    ) -> InboundRouting:
        """Create (or replace in place, when `existing` is given) the routing that sends calls
        for spec.e164 to the agent worker. Idempotent for the same spec."""
        ...

    async def deprovision_inbound_number(self, routing: InboundRouting) -> None:
        """Remove the routing. Missing objects are not an error."""
        ...

    async def hang_up(self, room: str) -> None:
        """End the call for everyone in it. A call that is already over is not an error."""
        ...

    async def transfer_call(
        self, *, room: str, participant_identity: str, destination: str, ringing_seconds: int = 30
    ) -> None:
        """Hand a phone caller to `destination` (E.164 or sip: URI) and leave the call.
        Raises CallNotAnswered or TelephonyError when the transfer doesn't happen."""
        ...

    async def provision_outbound_trunk(
        self, spec: OutboundTrunkSpec, existing_trunk_id: str | None = None
    ) -> str:
        """Create or replace the route for outgoing calls from spec.e164; returns its id."""
        ...

    async def deprovision_outbound_trunk(self, trunk_id: str) -> None: ...

    async def dispatch_agent(self, *, room: str, dispatch_metadata: dict[str, Any]) -> None:
        """Start the agent worker in `room` (created if needed)."""
        ...

    async def place_call(
        self,
        *,
        room: str,
        trunk_id: str,
        to: str,
        participant_identity: str,
        ringing_seconds: int = 30,
    ) -> None:
        """Dial `to` into `room` and return once answered; raises CallNotAnswered."""
        ...

    async def start_recording(self, *, room: str, storage_key: str) -> str:
        """Record the room's mixed audio to storage_key; returns a recording id."""
        ...

    async def stop_recording(self, recording_id: str) -> None: ...

    async def recording_status(self, recording_id: str) -> RecordingInfo: ...
