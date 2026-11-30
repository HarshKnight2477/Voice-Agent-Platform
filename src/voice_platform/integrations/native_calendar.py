"""The built-in booking calendar: availability and bookings stored in the platform.

Availability = the agent's opening hours (in the business's time zone), cut into slots,
minus what is already booked. Reservations are limited by seats per slot (party sizes add
up); appointments by how many can be served at once (staff, chairs). Bookings for the same
day take a database lock, so two callers can't take the last table at the same moment.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.models import Booking
from voice_platform.integrations.ports import (
    BookingConfirmation,
    BookingKind,
    BookingRequest,
    IntegrationError,
    Slot,
    SlotQuery,
)

_REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: easy to read out
_DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class CalendarSettings:
    slot_minutes: int = 30
    reservation_minutes: int = 90
    appointment_minutes: int = 30
    seats_per_slot: int = 40  # reservations: total guests that can be seated per slot
    parallel_appointments: int = 1  # appointments: how many at the same time
    max_party_size: int = 10
    min_notice_minutes: int = 60
    days_ahead: int = 60

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> CalendarSettings:
        allowed = {k: v for k, v in (raw or {}).items() if k in cls.__dataclass_fields__}
        return cls(**{k: int(v) for k, v in allowed.items()})


def new_reference() -> str:
    return "".join(secrets.choice(_REF_ALPHABET) for _ in range(6))


class NativeCalendar:
    def __init__(
        self,
        sm: async_sessionmaker[AsyncSession],
        organization_id: uuid.UUID,
        config: AgentConfig,
        settings: CalendarSettings | None = None,
        clock: Any = None,
    ) -> None:
        self._sm = sm
        self._org = organization_id
        self._config = config
        self._tz = ZoneInfo(config.business.timezone)
        self._s = settings or CalendarSettings()
        self._clock = clock or (lambda: datetime.now(UTC))

    # ------------------------------------------------------------ helpers

    def _duration(self, kind: BookingKind) -> timedelta:
        minutes = (
            self._s.reservation_minutes if kind == "reservation" else self._s.appointment_minutes
        )
        return timedelta(minutes=minutes)

    def _opening_ranges(self, day: date) -> list[tuple[datetime, datetime]]:
        ranges = self._config.business.hours.get(_DAY_KEYS[day.weekday()], [])  # type: ignore[call-overload]
        return [
            (datetime.combine(day, r.open, self._tz), datetime.combine(day, r.close, self._tz))
            for r in ranges
        ]

    def _candidate_starts(self, day: date, kind: BookingKind) -> list[datetime]:
        step, length = timedelta(minutes=self._s.slot_minutes), self._duration(kind)
        earliest = self._clock() + timedelta(minutes=self._s.min_notice_minutes)
        out = []
        for open_at, close_at in self._opening_ranges(day):
            t = open_at
            while t + length <= close_at:
                if t >= earliest:
                    out.append(t)
                t += step
        return out

    def _check_window(self, day: date) -> None:
        today = self._clock().astimezone(self._tz).date()
        if day < today:
            raise IntegrationError("invalid", "That date has already passed.")
        if day > today + timedelta(days=self._s.days_ahead):
            raise IntegrationError("invalid", f"Bookings open {self._s.days_ahead} days ahead.")

    async def _load(self, s: AsyncSession, day: date) -> list[Booking]:
        start = datetime.combine(day, time(0), self._tz)
        return list(
            await s.scalars(
                select(Booking).where(
                    Booking.status == "confirmed",
                    Booking.starts_at < start + timedelta(days=1, hours=12),
                    Booking.ends_at > start - timedelta(hours=12),
                )
            )
        )

    def _fits(
        self, bookings: list[Booking], kind: BookingKind, start: datetime, party: int
    ) -> bool:
        end = start + self._duration(kind)
        overlapping = [
            b for b in bookings if b.kind == kind and b.starts_at < end and b.ends_at > start
        ]
        if kind == "reservation":
            return sum(b.party_size for b in overlapping) + party <= self._s.seats_per_slot
        return len(overlapping) < self._s.parallel_appointments

    # ------------------------------------------------------------ SchedulingProvider

    async def find_slots(self, query: SlotQuery, limit: int = 4) -> list[Slot]:
        self._check_window(query.day)
        if query.kind == "reservation" and query.party_size > self._s.max_party_size:
            raise IntegrationError(
                "invalid", f"Online bookings are for up to {self._s.max_party_size} people."
            )
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            bookings = await self._load(s, query.day)
        free = [
            t
            for t in self._candidate_starts(query.day, query.kind)
            if self._fits(bookings, query.kind, t, query.party_size)
        ]
        if query.preferred_time is not None:
            wanted = datetime.combine(query.day, query.preferred_time, self._tz)
            free.sort(key=lambda t: abs((t - wanted).total_seconds()))
        return [Slot(t, t + self._duration(query.kind)) for t in free[:limit]]

    async def book(self, request: BookingRequest) -> BookingConfirmation:
        start = request.starts_at.astimezone(self._tz)
        day = start.date()
        self._check_window(day)
        if start not in self._candidate_starts(day, request.kind):
            raise IntegrationError("invalid", "That time isn't one we take bookings for.")
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            existing = await s.scalar(
                select(Booking).where(Booking.idempotency_key == request.idempotency_key)
            )
            if existing is not None:  # the same request again (retry): same answer
                return _confirmation(existing)
            # One booking at a time per business per day: no double-booking the last slot.
            await s.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                {"k": f"booking:{self._org}:{day.isoformat()}"},
            )
            if not self._fits(await self._load(s, day), request.kind, start, request.party_size):
                raise IntegrationError("conflict", "That time has just been taken.")
            for _ in range(5):
                booking = Booking(
                    organization_id=self._org,
                    reference=new_reference(),
                    kind=request.kind,
                    starts_at=start,
                    ends_at=start + self._duration(request.kind),
                    party_size=request.party_size,
                    customer_name=request.customer_name[:100],
                    customer_phone=request.customer_phone,
                    service=request.service[:100],
                    notes=request.notes[:500],
                    call_id=request.call_id,
                    idempotency_key=request.idempotency_key,
                )
                try:
                    async with s.begin_nested():
                        s.add(booking)
                        await s.flush()
                    return _confirmation(booking)
                except IntegrityError:  # reference collision (rare): try another
                    continue
            raise IntegrationError("unavailable", "Couldn't save the booking.")

    async def _find(self, s: AsyncSession, reference: str, customer_name: str) -> Booking:
        booking = await s.scalar(
            select(Booking)
            .where(
                Booking.reference == reference.strip().upper(),
                Booking.status == "confirmed",
                func.lower(Booking.customer_name) == customer_name.strip().lower(),
            )
            .with_for_update()
        )
        if booking is None:  # wrong reference or wrong name: same answer (no guessing)
            raise IntegrationError("not_found", "No booking matches that reference and name.")
        return booking

    async def cancel(self, reference: str, customer_name: str) -> BookingConfirmation:
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            booking = await self._find(s, reference, customer_name)
            booking.status = "cancelled"
            booking.cancelled_at = self._clock()
            await s.flush()
            return _confirmation(booking)

    async def lookup(self, reference: str) -> BookingConfirmation:
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            booking = await s.scalar(
                select(Booking).where(
                    Booking.reference == reference.strip().upper(), Booking.status == "confirmed"
                )
            )
        if booking is None:
            raise IntegrationError("not_found", "No booking with that reference.")
        return _confirmation(booking)

    async def reschedule(
        self, reference: str, customer_name: str, new_start: datetime
    ) -> BookingConfirmation:
        start = new_start.astimezone(self._tz)
        self._check_window(start.date())
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            booking = await self._find(s, reference, customer_name)
            kind: BookingKind = booking.kind  # type: ignore[assignment]
            if start not in self._candidate_starts(start.date(), kind):
                raise IntegrationError("invalid", "That time isn't one we take bookings for.")
            await s.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                {"k": f"booking:{self._org}:{start.date().isoformat()}"},
            )
            others = [b for b in await self._load(s, start.date()) if b.id != booking.id]
            if not self._fits(others, kind, start, booking.party_size):
                raise IntegrationError("conflict", "That time is taken.")
            booking.starts_at = start
            booking.ends_at = start + self._duration(kind)
            await s.flush()
            return _confirmation(booking)


def _confirmation(b: Booking) -> BookingConfirmation:
    return BookingConfirmation(
        reference=b.reference,
        starts_at=b.starts_at,
        ends_at=b.ends_at,
        party_size=b.party_size,
        customer_name=b.customer_name,
        kind=b.kind,  # type: ignore[arg-type]
        customer_phone=b.customer_phone,
    )
