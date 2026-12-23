"""The built-in booking calendar: availability and bookings stored in the platform.

The rules (opening hours in the business's time zone, people and their days, closed dates,
how many fit) are in diary.py; this file adds the database. Bookings for the same day take a
database lock, so two callers can't take the last table or the same doctor at once.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.diary import (
    CalendarSettings,
    Diary,
    phone_key,
    same_person,
)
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
NEXT_FREE_DAYS = 30  # how far ahead the "next free time" looks


def new_reference() -> str:
    return "".join(secrets.choice(_REF_ALPHABET) for _ in range(6))


def nearest(slots: list[Slot], day: date, wanted: time | None, diary: Diary) -> list[Slot]:
    if wanted is None:
        return slots
    at = datetime.combine(day, wanted, diary.tz)
    return sorted(slots, key=lambda s: abs((s.starts_at - at).total_seconds()))


def days_to_try(diary: Diary, query: SlotQuery) -> list[date]:
    first = max(query.day, diary.today)
    last = min(diary.last_day, first + timedelta(days=NEXT_FREE_DAYS))
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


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
        self.diary = Diary(config, settings or CalendarSettings(), clock)

    async def _load(self, s: AsyncSession, first: date, last: date | None = None) -> list[Booking]:
        start = datetime.combine(first, time(0), self.diary.tz)
        end = datetime.combine(last or first, time(0), self.diary.tz)
        return list(
            await s.scalars(
                select(Booking).where(
                    Booking.status == "confirmed",
                    Booking.starts_at < end + timedelta(days=1, hours=12),
                    Booking.ends_at > start - timedelta(hours=12),
                )
            )
        )

    async def _lock(self, s: AsyncSession, day: date) -> None:
        """One booking at a time per business per day: no double-booking the last slot."""
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
            {"k": f"booking:{self._org}:{day.isoformat()}"},
        )

    # ------------------------------------------------------------ SchedulingProvider

    async def find_slots(self, query: SlotQuery, limit: int = 4) -> list[Slot]:
        self.diary.check_window(query.day)
        self.diary.check_party(query.kind, query.party_size)
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            booked = await self._load(s, query.day)
        free = self.diary.free(booked, query)
        return nearest(free, query.day, query.preferred_time, self.diary)[:limit]

    async def free_by_day(self, query: SlotQuery) -> list[list[Slot]]:
        """Free times on each of the coming days that has any (one read of the diary)."""
        days = days_to_try(self.diary, query)
        if not days:
            return []
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            booked = await self._load(s, days[0], days[-1])
        found = []
        for day in days:
            free = self.diary.free(booked, replace(query, day=day))
            if free:
                found.append(nearest(free, day, query.preferred_time, self.diary))
        return found

    async def next_free(self, query: SlotQuery, limit: int = 2) -> list[Slot]:
        self.diary.check_party(query.kind, query.party_size)
        return [day[0] for day in (await self.free_by_day(query))[:limit]]

    async def find_bookings(self, customer_name: str, phone: str) -> list[BookingConfirmation]:
        key = phone_key(phone)
        if len(key) < 7:
            return []
        digits = func.regexp_replace(Booking.customer_phone, r"\D", "", "g")
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            rows = await s.scalars(
                select(Booking)
                .where(
                    Booking.status == "confirmed",
                    Booking.starts_at > self.diary.now(),
                    func.right(digits, 10) == key,
                )
                .order_by(Booking.starts_at)
                .limit(20)
            )
            return [_confirmation(b) for b in rows if same_person(b.customer_name, customer_name)]

    async def book(self, request: BookingRequest) -> BookingConfirmation:
        start = request.starts_at.astimezone(self.diary.tz)
        day = start.date()
        self.diary.check_window(day)
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            existing = await s.scalar(
                select(Booking).where(Booking.idempotency_key == request.idempotency_key)
            )
            if existing is not None:  # the same request again (retry): same answer
                return _confirmation(existing)
            await self._lock(s, day)
            person = self.diary.someone_for(
                await self._load(s, day), request.kind, start, request.party_size, request.staff
            )
            for _ in range(5):
                booking = Booking(
                    organization_id=self._org,
                    reference=new_reference(),
                    kind=request.kind,
                    starts_at=start,
                    ends_at=start + self.diary.length(request.kind, person),
                    party_size=request.party_size,
                    customer_name=request.customer_name[:100],
                    customer_phone=request.customer_phone,
                    service=request.service[:100],
                    staff=person.name if person else "",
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
            booking.cancelled_at = self.diary.now()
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
        start = new_start.astimezone(self.diary.tz)
        self.diary.check_window(start.date())
        async with tenant_transaction(self._sm, org_id=self._org, user_id=None) as s:
            booking = await self._find(s, reference, customer_name)
            kind: BookingKind = booking.kind  # type: ignore[assignment]
            await self._lock(s, start.date())
            others = [b for b in await self._load(s, start.date()) if b.id != booking.id]
            # A visit stays with the same person when it moves, if they still work here.
            known = {m.name for m in self.diary.settings.staff}
            who = booking.staff if booking.staff in known else ""
            person = self.diary.someone_for(others, kind, start, booking.party_size, who)
            booking.starts_at = start
            booking.ends_at = start + self.diary.length(kind, person)
            booking.staff = person.name if person else ""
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
        staff=b.staff,
    )


__all__ = ["CalendarSettings", "NativeCalendar", "new_reference"]
