"""Capability interfaces for a business's other systems.

The platform thinks in capabilities ("find free slots", "make a booking", "send a text"),
never in vendors. Each capability has a built-in implementation so a business can go live
with no integrations, and vendor adapters (Google Calendar, an SMS provider, the business's
own API) implement the same interface. Vendor payloads are mapped at the adapter edge.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Literal, Protocol

from voice_platform.agents.config_schema import AgentConfig

if TYPE_CHECKING:
    from voice_platform.integrations.diary import Diary

ErrorKind = Literal[
    "not_found", "conflict", "unauthorized", "rate_limited", "unavailable", "invalid"
]


class IntegrationError(Exception):
    """A provider failure mapped to a small set of kinds that tools can turn into
    something sayable. `message` is safe to show the business, never vendor internals."""

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


# ---------------------------------------------------------------- scheduling

BookingKind = Literal["reservation", "appointment"]


@dataclass(frozen=True)
class SlotQuery:
    kind: BookingKind
    day: date
    preferred_time: time | None = None
    party_size: int = 1
    service: str = ""
    staff: str = ""  # a person's name; "" or "any" = whoever is free


@dataclass(frozen=True)
class Slot:
    starts_at: datetime  # timezone-aware, in the business's time zone
    ends_at: datetime
    staff: str = ""  # who is free then, if the business books with named people


@dataclass(frozen=True)
class BookingRequest:
    kind: BookingKind
    starts_at: datetime
    party_size: int
    customer_name: str
    customer_phone: str | None
    service: str
    notes: str
    call_id: str | None
    idempotency_key: str
    staff: str = ""


@dataclass(frozen=True)
class BookingConfirmation:
    reference: str
    starts_at: datetime
    ends_at: datetime
    party_size: int
    customer_name: str
    kind: BookingKind = "reservation"
    customer_phone: str | None = None
    staff: str = ""
    source: str = "call"


class SchedulingProvider(Protocol):
    """Bound to one organization and agent configuration (hours, time zone)."""

    @property
    def diary(self) -> Diary:
        """The booking rules: opening hours, people, closed dates."""
        ...

    async def find_slots(self, query: SlotQuery, limit: int = 4) -> list[Slot]: ...

    async def next_free(self, query: SlotQuery, limit: int = 2) -> list[Slot]:
        """The first free times from `query.day` on, at most one per day, nearest to the
        preferred time if there is one."""
        ...

    async def find_bookings(self, customer_name: str, phone: str) -> list[BookingConfirmation]:
        """Coming bookings under both this name and this phone number, soonest first."""
        ...

    async def book(self, request: BookingRequest) -> BookingConfirmation: ...

    async def cancel(self, reference: str, customer_name: str) -> BookingConfirmation: ...

    async def lookup(self, reference: str) -> BookingConfirmation: ...

    async def reschedule(
        self, reference: str, customer_name: str, new_start: datetime
    ) -> BookingConfirmation: ...


# ---------------------------------------------------------------- messaging

Channel = Literal["sms", "email"]


@dataclass(frozen=True)
class OutgoingMessage:
    channel: Channel
    to: str
    body: str
    subject: str = ""
    call_id: str | None = None
    idempotency_key: str = ""


@dataclass(frozen=True)
class MessageReceipt:
    provider: str
    provider_message_id: str | None
    status: Literal["sent", "queued", "failed"]


class MessagingProvider(Protocol):
    name: str

    async def send(self, message: OutgoingMessage) -> MessageReceipt: ...


@dataclass(frozen=True)
class CallScope:
    """What a provider is bound to for one call."""

    organization_id: uuid.UUID
    config: AgentConfig
