"""Booking tools: reservations and appointments, through the SchedulingProvider.

The same tools work with the built-in calendar or a connected one (Google Calendar, a
booking system): the provider is chosen per business and handed to the call as
`services["scheduling"]`. Dates and times are the business's local time. Every change
needs the caller's confirmation (Tool Gateway) and carries an idempotency key, so a retry
can never book twice.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from voice_platform.integrations.ports import (
    BookingConfirmation,
    BookingKind,
    BookingRequest,
    IntegrationError,
    SchedulingProvider,
    SlotQuery,
)
from voice_platform.tools.base import SideEffect, ToolContext, ToolDefinition, ToolFailure

_PHONE = re.compile(r"^\+?[0-9][0-9 ()-]{6,18}[0-9]$")


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _When(_Args):
    date: str = Field(description="Local date as YYYY-MM-DD. Work it out from today's date.")
    time: str | None = Field(default=None, description="Local time as HH:MM (24-hour).")

    @field_validator("date")
    @classmethod
    def _date(cls, v: str) -> str:
        date.fromisoformat(v)
        return v

    @field_validator("time")
    @classmethod
    def _time(cls, v: str | None) -> str | None:
        if v is not None:
            time.fromisoformat(v)
        return v


class AvailabilityArgs(_When):
    party_size: int = Field(default=1, ge=1, le=500)
    service: str = Field(default="", max_length=100)


class BookArgs(_When):
    time: str = Field(description="Local time as HH:MM (24-hour), one of the free slots.")
    customer_name: str = Field(min_length=1, max_length=100)
    customer_phone: str | None = Field(default=None, max_length=25)
    party_size: int = Field(default=1, ge=1, le=500)
    service: str = Field(default="", max_length=100)
    notes: str = Field(default="", max_length=500)

    @field_validator("customer_phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        if v is not None and not _PHONE.match(v):
            raise ValueError("not a phone number")
        return v


class ReferenceArgs(_Args):
    reference: str = Field(min_length=4, max_length=12, description="The booking reference.")
    customer_name: str = Field(min_length=1, max_length=100)


class RescheduleArgs(ReferenceArgs):
    date: str = Field(description="New local date as YYYY-MM-DD.")
    time: str = Field(description="New local time as HH:MM (24-hour).")

    @field_validator("date")
    @classmethod
    def _date(cls, v: str) -> str:
        date.fromisoformat(v)
        return v

    @field_validator("time")
    @classmethod
    def _time(cls, v: str) -> str:
        time.fromisoformat(v)
        return v


class SlotsResult(BaseModel):
    free_times: list[str]  # "HH:MM", nearest to the requested time first
    note: str


class BookingResult(BaseModel):
    reference: str
    date: str
    time: str
    party_size: int
    name: str


def _provider(ctx: ToolContext) -> SchedulingProvider:
    provider: SchedulingProvider | None = ctx.services.get("scheduling")
    if provider is None:
        raise ToolFailure(
            "unavailable", "Bookings can't be made right now; offer to take a message."
        )
    return provider


def _speakable(exc: IntegrationError) -> ToolFailure:
    hints = {
        "conflict": "That time was just taken; offer the other free times.",
        "not_found": "No booking matches; ask the caller to check the reference and name.",
        "invalid": exc.message,
    }
    return ToolFailure(
        exc.kind, hints.get(exc.kind, "The booking system isn't responding; offer a message.")
    )


def _local(ctx: ToolContext, day: str, at: str) -> datetime:
    return datetime.combine(
        date.fromisoformat(day), time.fromisoformat(at), ZoneInfo(ctx.config.business.timezone)
    )


def _result(c: BookingConfirmation, tz: str) -> BookingResult:
    local = c.starts_at.astimezone(ZoneInfo(tz))
    return BookingResult(
        reference=c.reference,
        date=local.date().isoformat(),
        time=local.strftime("%H:%M"),
        party_size=c.party_size,
        name=c.customer_name,
    )


def _make_find(kind: BookingKind) -> Any:
    async def handler(ctx: ToolContext, args: AvailabilityArgs) -> SlotsResult:
        try:
            slots = await _provider(ctx).find_slots(
                SlotQuery(
                    kind=kind,
                    day=date.fromisoformat(args.date),
                    preferred_time=time.fromisoformat(args.time) if args.time else None,
                    party_size=args.party_size,
                    service=args.service,
                )
            )
        except IntegrationError as exc:
            raise _speakable(exc) from exc
        tz = ZoneInfo(ctx.config.business.timezone)
        times = [s.starts_at.astimezone(tz).strftime("%H:%M") for s in slots]
        note = "Offer up to two of these." if times else "Nothing free that day; offer another day."
        return SlotsResult(free_times=times, note=note)

    return handler


def _make_book(kind: BookingKind) -> Any:
    async def handler(ctx: ToolContext, args: BookArgs) -> BookingResult:
        try:
            c = await _provider(ctx).book(
                BookingRequest(
                    kind=kind,
                    starts_at=_local(ctx, args.date, args.time),
                    party_size=args.party_size,
                    customer_name=args.customer_name,
                    customer_phone=args.customer_phone,
                    service=args.service,
                    notes=args.notes,
                    call_id=ctx.call_id,
                    idempotency_key=ctx.idempotency_key,
                )
            )
        except IntegrationError as exc:
            raise _speakable(exc) from exc
        return _result(c, ctx.config.business.timezone)

    return handler


async def _cancel(ctx: ToolContext, args: ReferenceArgs) -> BookingResult:
    try:
        c = await _provider(ctx).cancel(args.reference, args.customer_name)
    except IntegrationError as exc:
        raise _speakable(exc) from exc
    return _result(c, ctx.config.business.timezone)


async def _reschedule(ctx: ToolContext, args: RescheduleArgs) -> BookingResult:
    try:
        c = await _provider(ctx).reschedule(
            args.reference, args.customer_name, _local(ctx, args.date, args.time)
        )
    except IntegrationError as exc:
        raise _speakable(exc) from exc
    return _result(c, ctx.config.business.timezone)


def spoken_when(day: str, at: str) -> str:
    """'Tuesday 1 December at 7:30 pm': how a person says it, not '2026-12-01 19:30'."""
    d, t = date.fromisoformat(day), time.fromisoformat(at)
    clock = t.strftime("%I:%M %p").lstrip("0").replace(":00", "").lower()
    return f"{d.strftime('%A')} {d.day} {d.strftime('%B')} at {clock}"


def _readback_booking(what: str) -> Any:
    def readback(a: BookArgs) -> str:
        people = f" for {a.party_size}" if a.party_size > 1 else ""
        return f"{what}{people} on {spoken_when(a.date, a.time)}, under the name {a.customer_name}"

    return readback


def _find_tool(name: str, kind: BookingKind, scope: str, what: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=f"Find free {what} times on a date, nearest to the time the caller wants. "
        "Use it before offering any time; never guess availability.",
        input_model=AvailabilityArgs,
        output_model=SlotsResult,
        handler=_make_find(kind),
        required_scopes=frozenset({scope}),
        timeout_ms=3000,
        max_attempts=2,
        max_calls_per_call=15,
    )


def _book_tool(name: str, kind: BookingKind, scope: str, what: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=f"Book a {what} at one of the free times. Needs date, time, the caller's "
        "name (and party size for tables). Read the details back and get a yes first.",
        input_model=BookArgs,
        output_model=BookingResult,
        handler=_make_book(kind),
        required_scopes=frozenset({scope}),
        side_effect=SideEffect.REVERSIBLE,
        requires_confirmation=True,
        readback=_readback_booking(f"a {what}"),
        timeout_ms=5000,
        max_calls_per_call=3,
    )


CHECK_AVAILABILITY = _find_tool("check_availability", "reservation", "reservations:read", "table")
CREATE_RESERVATION = _book_tool("create_reservation", "reservation", "reservations:create", "table")
GET_APPOINTMENT_SLOTS = _find_tool(
    "get_appointment_slots", "appointment", "appointments:read", "appointment"
)
BOOK_APPOINTMENT = _book_tool(
    "book_appointment", "appointment", "appointments:create", "appointment"
)


def _cancel_tool(name: str, scope: str, what: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=f"Cancel a {what}. Needs the booking reference and the name it's under. "
        "Confirm with the caller first.",
        input_model=ReferenceArgs,
        output_model=BookingResult,
        handler=_cancel,
        required_scopes=frozenset({scope}),
        side_effect=SideEffect.REVERSIBLE,
        requires_confirmation=True,
        readback=lambda a: f"cancel booking {a.reference} under {a.customer_name}",
        timeout_ms=5000,
        max_calls_per_call=3,
    )


CANCEL_RESERVATION = _cancel_tool("cancel_reservation", "reservations:cancel", "reservation")
CANCEL_APPOINTMENT = _cancel_tool("cancel_appointment", "appointments:cancel", "appointment")
RESCHEDULE_APPOINTMENT = ToolDefinition(
    name="reschedule_appointment",
    description="Move an appointment to a new free time. Needs the reference, the name it's "
    "under, and the new date and time. Confirm with the caller first.",
    input_model=RescheduleArgs,
    output_model=BookingResult,
    handler=_reschedule,
    required_scopes=frozenset({"appointments:update"}),
    side_effect=SideEffect.REVERSIBLE,
    requires_confirmation=True,
    readback=lambda a: f"move booking {a.reference} to {spoken_when(a.date, a.time)}",
    timeout_ms=5000,
    max_calls_per_call=3,
)

SCHEDULING_TOOLS = (
    CHECK_AVAILABILITY,
    CREATE_RESERVATION,
    CANCEL_RESERVATION,
    GET_APPOINTMENT_SLOTS,
    BOOK_APPOINTMENT,
    RESCHEDULE_APPOINTMENT,
    CANCEL_APPOINTMENT,
)
