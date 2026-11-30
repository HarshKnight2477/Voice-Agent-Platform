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


class TelephonyError(Exception):
    """The media server rejected or failed a telephony change. Message is safe to log."""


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

    async def provision_inbound_number(
        self, spec: InboundNumberSpec, existing: InboundRouting | None = None
    ) -> InboundRouting:
        """Create (or replace in place, when `existing` is given) the routing that sends calls
        for spec.e164 to the agent worker. Idempotent for the same spec."""
        ...

    async def deprovision_inbound_number(self, routing: InboundRouting) -> None:
        """Remove the routing. Missing objects are not an error."""
        ...
