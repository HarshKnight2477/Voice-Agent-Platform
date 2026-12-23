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

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from voice_platform.integrations.diary import suited
from voice_platform.integrations.ports import (
    BookingConfirmation,
    BookingKind,
    BookingRequest,
    IntegrationError,
    SchedulingProvider,
    Slot,
    SlotQuery,
)
from voice_platform.tools.base import SideEffect, ToolContext, ToolDefinition, ToolFailure

_PHONE = re.compile(r"^\+?[0-9][0-9 ()-]{6,18}[0-9]$")


_STAFF = "Name of the person the appointment is with, e.g. a doctor. Empty: whoever is free."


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
    staff: str = Field(default="", max_length=80, description=_STAFF)


class BookArgs(_When):
    time: str = Field(description="Local time as HH:MM (24-hour), one of the free slots.")
    customer_name: str = Field(min_length=1, max_length=100)
    customer_phone: str | None = Field(default=None, max_length=25)
    party_size: int = Field(default=1, ge=1, le=500)
    service: str = Field(default="", max_length=100)
    staff: str = Field(default="", max_length=80, description=_STAFF)
    notes: str = Field(default="", max_length=500)

    @field_validator("customer_phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        if v is not None and not _PHONE.match(v):
            raise ValueError("not a phone number")
        return v


class ReferenceArgs(_Args):
    """Which booking: by its reference, or by the phone number it was made with."""

    customer_name: str = Field(min_length=1, max_length=100)
    reference: str = Field(
        default="", max_length=12, description="The booking reference, if the caller has it."
    )
    customer_phone: str = Field(
        default="", max_length=25, description="Phone number on the booking, without a reference."
    )

    @model_validator(mode="after")
    def _one_of(self) -> ReferenceArgs:
        if len(self.reference) < 4 and not _PHONE.match(self.customer_phone):
            raise ValueError("a reference or the phone number on the booking is needed")
        return self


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
    next_free: list[str] = Field(default_factory=list)  # on other days, ready to say


class BookingResult(BaseModel):
    reference: str
    date: str
    time: str
    party_size: int
    name: str
    staff: str = ""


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
        staff=c.staff,
    )


def say_slot(slot: Slot, tz: str, *, with_staff: bool = False) -> str:
    """'Monday 28 December at 9 am', with 'with Dr. Rao' if asked."""
    local = slot.starts_at.astimezone(ZoneInfo(tz))
    who = f" with {slot.staff}" if with_staff and slot.staff else ""
    return f"{spoken_when(local.date().isoformat(), local.strftime('%H:%M'))}{who}"


def _make_find(kind: BookingKind) -> Any:
    async def handler(ctx: ToolContext, args: AvailabilityArgs) -> SlotsResult:
        provider = _provider(ctx)
        tz = ctx.config.business.timezone
        query = SlotQuery(
            kind=kind,
            day=date.fromisoformat(args.date),
            preferred_time=time.fromisoformat(args.time) if args.time else None,
            party_size=args.party_size,
            service=args.service,
            staff=args.staff,
        )
        try:
            slots = await provider.find_slots(query)
            if slots:
                times = [s.starts_at.astimezone(ZoneInfo(tz)).strftime("%H:%M") for s in slots]
                return SlotsResult(free_times=times, note="Offer up to two of these.")
            why = provider.diary.why_nothing(query)
            others = await provider.next_free(query)
        except IntegrationError as exc:
            raise _speakable(exc) from exc
        if not others:
            return SlotsResult(
                free_times=[],
                note=f"Tell the caller {why}, and that nothing is free in the coming weeks. "
                "Offer to take a message.",
            )
        said = [say_slot(s, tz, with_staff=True) for s in others]
        return SlotsResult(
            free_times=[],
            next_free=said,
            note=f"Tell the caller {why}, and offer the next free time: {' or '.join(said)}.",
        )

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
                    staff=args.staff,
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


def say_phone(phone: str) -> str:
    """'98111 22233': in groups, the way people read a number back."""
    digits = re.sub(r"\D", "", phone)
    lead, rest = digits[:-10], digits[-10:]
    if len(rest) < 10:
        return digits
    return f"{'+' + lead + ' ' if lead.strip('0') else ''}{rest[:5]} {rest[5:]}"


def say_reference(reference: str) -> str:
    """'K 7 P, 2 Q X': letter by letter, so a voice doesn't try to say it as a word."""
    half = (len(reference) + 1) // 2
    return ", ".join(" ".join(part) for part in (reference[:half], reference[half:]) if part)


def _readback_booking(what: str) -> Any:
    def readback(a: BookArgs) -> str:
        people = f" for {a.party_size}" if a.party_size > 1 else ""
        who = f" with {a.staff}" if a.staff else ""
        phone = f", phone {say_phone(a.customer_phone)}" if a.customer_phone and a.staff else ""
        when = spoken_when(a.date, a.time)
        return f"{what}{people}{who} on {when}, under the name {a.customer_name}{phone}"

    return readback


def _prepare_book(kind: BookingKind, readback: Any) -> Any:
    """Decides who it's with before reading it back, so a yes to "with Dr. Rao" books Dr. Rao."""

    async def prepare(ctx: ToolContext, args: BookArgs) -> tuple[BookArgs, str]:
        provider = ctx.services.get("scheduling")
        if provider is None or kind != "appointment":
            return args, readback(args)
        if not provider.diary.settings.staff:
            exact = args.model_copy(update={"staff": ""})
            return exact, readback(exact)
        at = _local(ctx, args.date, args.time)
        try:
            slots = await provider.find_slots(
                SlotQuery(kind, at.date(), at.timetz().replace(tzinfo=None), staff=args.staff),
                limit=1,
            )
        except IntegrationError as exc:
            raise _speakable(exc) from exc
        if not slots or slots[0].starts_at != at:
            raise ToolFailure("conflict", "That time isn't free; offer the other free times.")
        exact = args.model_copy(update={"staff": slots[0].staff})
        return exact, readback(exact)

    return prepare


async def _which(ctx: ToolContext, args: ReferenceArgs) -> BookingConfirmation:
    """The booking the caller means. The phone number and the name must both match, and a
    miss never says which of them was wrong."""
    provider = _provider(ctx)
    try:
        found = await provider.find_bookings(args.customer_name, args.customer_phone)
        if args.reference:  # one of several, chosen by the caller
            found = [c for c in found if c.reference == args.reference]
    except IntegrationError as exc:
        raise _speakable(exc) from exc
    if not found:
        raise ToolFailure(
            "not_found", "No booking matches that name and number; ask the caller to check both."
        )
    return found[0]


def booking_in_words(c: BookingConfirmation, tz: str) -> str:
    """'the appointment with Dr. Rao on Thursday 24 December at 10 am'."""
    local = c.starts_at.astimezone(ZoneInfo(tz))
    what = "appointment" if c.kind == "appointment" else f"table for {c.party_size}"
    who = f" with {c.staff}" if c.staff else ""
    return f"the {what}{who} on {spoken_when(local.date().isoformat(), local.strftime('%H:%M'))}"


async def _prepare_cancel(ctx: ToolContext, args: ReferenceArgs) -> tuple[ReferenceArgs, str]:
    if (
        not args.customer_phone
    ):  # nothing about the booking is said until reference and name both fit
        return args, f"cancel booking {args.reference} under {args.customer_name}"
    c = await _which(ctx, args)
    exact = args.model_copy(update={"reference": c.reference, "customer_name": c.customer_name})
    return exact, f"cancel {booking_in_words(c, ctx.config.business.timezone)}"


async def _prepare_move(ctx: ToolContext, args: RescheduleArgs) -> tuple[RescheduleArgs, str]:
    to = spoken_when(args.date, args.time)
    if not args.customer_phone:
        return args, f"move booking {args.reference} to {to}"
    c = await _which(ctx, args)
    exact = args.model_copy(update={"reference": c.reference, "customer_name": c.customer_name})
    return exact, f"move {booking_in_words(c, ctx.config.business.timezone)} to {to}"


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
        prepare=_prepare_book(
            kind, _readback_booking(f"a{'n' if what[0] in 'aeiou' else ''} {what}")
        ),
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
        description=f"Cancel a {what}. Needs the name it's under and either the booking "
        "reference or the phone number it was made with. Confirm with the caller first.",
        input_model=ReferenceArgs,
        output_model=BookingResult,
        handler=_cancel,
        required_scopes=frozenset({scope}),
        side_effect=SideEffect.REVERSIBLE,
        requires_confirmation=True,
        prepare=_prepare_cancel,
        timeout_ms=5000,
        max_calls_per_call=3,
    )


CANCEL_RESERVATION = _cancel_tool("cancel_reservation", "reservations:cancel", "reservation")
CANCEL_APPOINTMENT = _cancel_tool("cancel_appointment", "appointments:cancel", "appointment")
RESCHEDULE_APPOINTMENT = ToolDefinition(
    name="reschedule_appointment",
    description="Move an appointment to a new free time. Needs the name it's under, the "
    "reference or the phone number it was made with, and the new date and time. Confirm with "
    "the caller first.",
    input_model=RescheduleArgs,
    output_model=BookingResult,
    handler=_reschedule,
    required_scopes=frozenset({"appointments:update"}),
    side_effect=SideEffect.REVERSIBLE,
    requires_confirmation=True,
    prepare=_prepare_move,
    timeout_ms=5000,
    max_calls_per_call=3,
)


class PeopleResult(BaseModel):
    people: str


class NeedArgs(_Args):
    need: str = Field(default="", max_length=200, description="What the caller needs help with.")


async def _find_provider(ctx: ToolContext, args: NeedArgs) -> PeopleResult:
    diary = _provider(ctx).diary
    person = suited(args.need, diary.settings.staff)
    best = f"Best for this: {person.name}.\n" if person else ""
    return PeopleResult(people=best + (diary.facts() or "Anyone on the team can help."))


FIND_PROVIDER = ToolDefinition(
    name="find_provider",
    description="Who callers can book with (doctors, dentists, stylists), what they do and "
    "which days they are in.",
    input_model=NeedArgs,
    output_model=PeopleResult,
    handler=_find_provider,
    required_scopes=frozenset({"providers:read"}),
    max_attempts=2,
    max_calls_per_call=10,
)

SCHEDULING_TOOLS = (
    FIND_PROVIDER,
    CHECK_AVAILABILITY,
    CREATE_RESERVATION,
    CANCEL_RESERVATION,
    GET_APPOINTMENT_SLOTS,
    BOOK_APPOINTMENT,
    RESCHEDULE_APPOINTMENT,
    CANCEL_APPOINTMENT,
)
