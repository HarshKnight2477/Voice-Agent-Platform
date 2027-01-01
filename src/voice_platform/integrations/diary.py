"""The booking rules of the built-in calendar, with no database: which times exist, who takes
them, and what is still free. The calendar (native_calendar.py) and the test sandbox
(agent_tests/runner.py) both use it, so a test call books by the same rules as a real one.

A business can list the people who take appointments (doctors, dentists, stylists). Each has
their own days, hours and visit length, takes one appointment at a time, and can be away.
Without a list, appointments are limited by `parallel_appointments`.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from voice_platform.agents.config_schema import AgentConfig, DayHours, Weekday
from voice_platform.integrations.ports import BookingKind, IntegrationError, Slot, SlotQuery

DAY_KEYS: tuple[Weekday, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
BLOCK = "block"  # a booking's source: time blocked on the dashboard, with no customer
ANYONE = "any"  # the caller doesn't mind who they see


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class StaffMember(_Strict):
    """Someone appointments are booked with."""

    name: str = Field(min_length=1, max_length=80, description="As callers say it")
    role: str = Field(default="", max_length=80, description="e.g. General physician")
    helps_with: list[Annotated[str, Field(min_length=2, max_length=40)]] = Field(
        default_factory=list,
        max_length=40,
        description="Words that mean this person, e.g. fever, cough",
    )
    first_choice: bool = Field(
        default=False, description="Sees callers who don't know who they need"
    )
    # Days missing from the map are days off. Empty: the business's opening hours.
    hours: dict[Weekday, list[DayHours]] = Field(default_factory=dict)
    appointment_minutes: int | None = Field(default=None, ge=5, le=480)
    away: list[date] = Field(default_factory=list, max_length=200)


class ClosedDate(_Strict):
    day: date
    reason: str = Field(default="", max_length=80)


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
    staff: tuple[StaffMember, ...] = field(default=())
    closed_dates: tuple[ClosedDate, ...] = field(default=())

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> CalendarSettings:
        values: dict[str, Any] = {}
        for k, v in (raw or {}).items():
            if k == "staff":
                values[k] = tuple(StaffMember.model_validate(m) for m in v or ())
            elif k == "closed_dates":
                values[k] = tuple(ClosedDate.model_validate(d) for d in v or ())
            elif k in cls.__dataclass_fields__:
                values[k] = int(v)
        return cls(**values)


class Booked(Protocol):
    """What the rules need to know about something already booked."""

    @property
    def kind(self) -> str: ...
    @property
    def starts_at(self) -> datetime: ...
    @property
    def ends_at(self) -> datetime: ...
    @property
    def party_size(self) -> int: ...
    @property
    def staff(self) -> str: ...
    @property
    def source(self) -> str: ...


# ---------------------------------------------------------------- finding the right person

_TITLES = frozenset({"dr", "doctor", "doc", "mr", "mrs", "ms", "miss", "prof", "professor"})
_DOESNT_MIND = re.compile(
    r"\b(any ?(one|body)|any (doctor|dentist|stylist|of them)|whoever|don'?t mind|"
    r"do not mind|no preference|doesn'?t matter|does not matter|either|you (choose|decide|pick)|"
    r"first available|whichever)\b",
    re.IGNORECASE,
)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", text.lower().replace("'s", ""))


def _name_words(name: str) -> list[str]:
    return [w for w in _words(name) if w not in _TITLES and len(w) > 1]


_SOUNDS = str.maketrans("dbgzvcq", "tpksfkk", "aeiouhwy")


def _sound(word: str) -> str:
    """Roughly how a word sounds, as consonants: "Mehta", "Mata" and "Maida" are all "mt"."""
    return re.sub(r"(.)\1+", r"\1", word.translate(_SOUNDS))


def named(text: str, staff: Sequence[StaffMember]) -> StaffMember | None:
    """The person the caller named, allowing for how speech-to-text spells names
    ("Doctor Raw" for Dr. Rao) only right after a title, so ordinary words never match."""
    said = _words(text)
    exact = [m for m in staff if set(_name_words(m.name)) & set(said)]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:  # two people share a name: needs the other name too
        full = [m for m in exact if set(_name_words(m.name)) <= set(said)]
        return full[0] if len(full) == 1 else None
    after_title = [said[i + 1] for i, w in enumerate(said[:-1]) if w in _TITLES]
    best: tuple[float, StaffMember] | None = None
    for m in staff:
        for w in _name_words(m.name):
            for heard in after_title:
                score = difflib.SequenceMatcher(None, w, heard).ratio()
                if score >= 0.66 and (best is None or score > best[0]):
                    best = (score, m)
    if best is not None:
        return best[1]
    # Nothing is spelled like it: does exactly one name sound like it?
    for heard in after_title:
        alike = [m for m in staff if _sound(heard) in {_sound(w) for w in _name_words(m.name)}]
        if not alike and len(_sound(heard)) > 2:  # "Doctor Maiden"
            alike = [
                m for m in staff if _sound(heard)[:-1] in {_sound(w) for w in _name_words(m.name)}
            ]
        if len(alike) == 1:
            return alike[0]
    return None


def with_names_right(text: str, staff: Sequence[StaffMember]) -> str:
    """ "How much is Dr. Maida?" as the caller meant it: "How much is Dr. Mehta?"."""

    def right(m: re.Match[str]) -> str:
        person = named(m[0], staff)
        return person.name if person else m[0]

    return re.sub(r"\b(?:dr\.?|doctor)\s+[a-z]+", right, text, flags=re.IGNORECASE)


def suited(text: str, staff: Sequence[StaffMember]) -> StaffMember | None:
    """The person whose `helps_with` words or role the caller mentioned. The longest match
    wins, so "skin rash" beats "rash"."""
    said = f" {' '.join(_words(text))} "
    best: tuple[int, StaffMember] | None = None
    for m in staff:
        for phrase in (*m.helps_with, m.role):
            p = " ".join(_words(phrase))
            if p and re.search(rf" {re.escape(p)}(s|es)? ", said):
                if best is None or len(p) > best[0]:
                    best = (len(p), m)
    return best[1] if best else None


def choose(text: str, staff: Sequence[StaffMember]) -> str | None:
    """Who the caller wants: a name, "any", or None if they didn't say."""
    person = named(text, staff)
    if person is None and _DOESNT_MIND.search(text):
        return ANYONE
    person = person or suited(text, staff)
    return person.name if person else None


# ---------------------------------------------------------------- free times


class Diary:
    def __init__(
        self,
        config: AgentConfig,
        settings: CalendarSettings,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.tz = ZoneInfo(config.business.timezone)
        self.settings = settings
        self.now = clock or (lambda: datetime.now(UTC))

    @property
    def today(self) -> date:
        return self.now().astimezone(self.tz).date()

    @property
    def last_day(self) -> date:
        return self.today + timedelta(days=self.settings.days_ahead)

    def person(self, who: str) -> StaffMember | None:
        """The staff member for a stored or spoken name; None for "anyone"."""
        if not self.settings.staff or not who.strip() or who == ANYONE:
            return None
        found = next((m for m in self.settings.staff if m.name.lower() == who.lower()), None)
        found = found or named(f"dr {who}", self.settings.staff) or suited(who, self.settings.staff)
        if found is None:
            names = ", ".join(m.name for m in self.settings.staff)
            raise IntegrationError(
                "invalid", f"Nobody by that name. Appointments are with {names}."
            )
        return found

    def length(self, kind: BookingKind, person: StaffMember | None = None) -> timedelta:
        if kind == "reservation":
            return timedelta(minutes=self.settings.reservation_minutes)
        own = person.appointment_minutes if person else None
        return timedelta(minutes=own or self.settings.appointment_minutes)

    def closed_reason(self, day: date) -> str | None:
        """Why the whole business is shut that day, "" if it just isn't an opening day,
        None if it's open."""
        special = next((c for c in self.settings.closed_dates if c.day == day), None)
        if special is not None:
            return special.reason
        return None if self.config.business.hours.get(DAY_KEYS[day.weekday()]) else ""

    def _ranges(self, day: date, person: StaffMember | None) -> list[DayHours]:
        if any(c.day == day for c in self.settings.closed_dates):
            return []
        if person is not None and day in person.away:
            return []
        hours = person.hours if person and person.hours else self.config.business.hours
        return hours.get(DAY_KEYS[day.weekday()], [])

    def works(self, day: date, person: StaffMember | None) -> bool:
        return bool(self._ranges(day, person))

    def starts(
        self, day: date, kind: BookingKind, person: StaffMember | None = None
    ) -> list[datetime]:
        """Every start time that day, booked or not."""
        step, length = timedelta(minutes=self.settings.slot_minutes), self.length(kind, person)
        earliest = self.now() + timedelta(minutes=self.settings.min_notice_minutes)
        out = []
        for r in self._ranges(day, person):
            t = datetime.combine(day, r.open, self.tz)
            close = datetime.combine(day, r.close, self.tz)
            while t + length <= close:
                if t >= earliest:
                    out.append(t)
                t += step
        return out

    def check_window(self, day: date) -> None:
        if day < self.today:
            raise IntegrationError("invalid", "That date has already passed.")
        if day > self.last_day:
            raise IntegrationError(
                "invalid", f"Bookings open {self.settings.days_ahead} days ahead."
            )

    def check_party(self, kind: BookingKind, size: int) -> None:
        if kind == "reservation" and size > self.settings.max_party_size:
            raise IntegrationError(
                "invalid", f"Online bookings are for up to {self.settings.max_party_size} people."
            )

    def fits(
        self,
        booked: Iterable[Booked],
        kind: BookingKind,
        start: datetime,
        party: int,
        person: StaffMember | None = None,
    ) -> bool:
        end = start + self.length(kind, person)
        overlapping = [b for b in booked if b.starts_at < end and b.ends_at > start]
        if any(
            b.source == BLOCK and (not b.staff or (person is not None and b.staff == person.name))
            for b in overlapping
        ):
            return False
        same_time = [b for b in overlapping if b.kind == kind and b.source != BLOCK]
        if kind == "reservation":
            return sum(b.party_size for b in same_time) + party <= self.settings.seats_per_slot
        if person is not None:
            return not any(b.staff == person.name for b in same_time)
        return len(same_time) < self.settings.parallel_appointments

    def _people(self, kind: BookingKind, who: str) -> list[StaffMember | None]:
        if kind == "reservation" or not self.settings.staff:
            return [None]
        one = self.person(who)
        return [one] if one else list(self.settings.staff)

    def free(self, booked: Sequence[Booked], query: SlotQuery) -> list[Slot]:
        """Free times that day, in order; with several people, each time goes to the first of
        them who is free."""
        out: dict[datetime, Slot] = {}
        for person in self._people(query.kind, query.staff):
            for t in self.starts(query.day, query.kind, person):
                if t not in out and self.fits(booked, query.kind, t, query.party_size, person):
                    name = person.name if person else ""
                    out[t] = Slot(t, t + self.length(query.kind, person), name)
        return [out[t] for t in sorted(out)]

    def someone_for(
        self, booked: Sequence[Booked], kind: BookingKind, start: datetime, party: int, who: str
    ) -> StaffMember | None:
        """Who takes a booking at exactly `start`. Raises if it isn't a time they take, or if
        it's already taken."""
        people = self._people(kind, who)
        offered = [p for p in people if start in self.starts(start.date(), kind, p)]
        if not offered:
            raise IntegrationError("invalid", "That time isn't one we take bookings for.")
        for person in offered:
            if self.fits(booked, kind, start, party, person):
                return person
        raise IntegrationError("conflict", "That time has just been taken.")

    # ------------------------------------------------------------ in words, for the agent

    def closed_that_day(self, query: SlotQuery) -> str | None:
        """Why nobody works that day, or None if somebody does."""
        people = self._people(query.kind, query.staff)
        return None if any(self.works(query.day, p) for p in people) else self.why_nothing(query)

    def why_nothing(self, query: SlotQuery) -> str:
        """Why that day has no free times, as the end of "Sorry, ..."."""
        name = DAY_NAMES[query.day.weekday()]
        reason = self.closed_reason(query.day)
        if reason:
            return f"we're closed on {name} {query.day.day} {query.day:%B} for {reason}"
        person = self.person(query.staff) if query.kind == "appointment" else None
        if not any(self.works(query.day, p) for p in self._people(query.kind, query.staff)):
            if reason is None and person is not None:
                return f"{person.name} isn't in on {name} {query.day.day} {query.day:%B}"
            return f"we're closed on {name}s"
        who = f"{person.name} has nothing left" if person else "there's nothing left"
        return f"{who} {'today' if query.day == self.today else f'on {name} {query.day.day}'}"

    def facts(self) -> str:
        """For the agent's instructions: who can be booked and when, and closed dates ahead."""
        lines = []
        if self.settings.staff:
            lines.append("People callers can book with (use their names, never he or she):")
            for m in self.settings.staff:
                days = _days_in_words(m.hours or self.config.business.hours)
                role = f", {m.role}" if m.role else ""
                away = [d for d in sorted(m.away) if self.today <= d <= self.last_day][:5]
                gone = f"; away {', '.join(f'{d.day} {d:%B}' for d in away)}" if away else ""
                lines.append(f"- {m.name}{role}: {days}{gone}")
        closed = sorted(
            (c for c in self.settings.closed_dates if self.today <= c.day <= self.last_day),
            key=lambda c: c.day,
        )
        if closed:
            lines.append(
                "Closed on: "
                + "; ".join(
                    f"{DAY_NAMES[c.day.weekday()]} {c.day.day} {c.day:%B}"
                    + (f" ({c.reason})" if c.reason else "")
                    for c in closed[:10]
                )
            )
        return "\n".join(lines)


def _clock(t: time) -> str:
    return t.strftime("%I:%M %p").lstrip("0").replace(":00", "").lower()


def _days_in_words(hours: dict[Weekday, list[DayHours]]) -> str:
    """ "Monday to Friday 9 am to 1 pm; Saturday 10 am to 12 pm"."""
    runs: list[tuple[int, int, str]] = []
    for i, key in enumerate(DAY_KEYS):
        ranges = hours.get(key) or []
        text = " and ".join(f"{_clock(r.open)} to {_clock(r.close)}" for r in ranges)
        if not text:
            continue
        if runs and runs[-1][1] == i - 1 and runs[-1][2] == text:
            runs[-1] = (runs[-1][0], i, text)
        else:
            runs.append((i, i, text))
    parts = []
    for first, last, text in runs:
        if first == last:
            days = DAY_NAMES[first]
        elif last == first + 1:
            days = f"{DAY_NAMES[first]} and {DAY_NAMES[last]}"
        else:
            days = f"{DAY_NAMES[first]} to {DAY_NAMES[last]}"
        parts.append(f"{days} {text}")
    return "; ".join(parts) or "no days set"


# ---------------------------------------------------------------- finding someone's booking


def phone_key(phone: str | None) -> str:
    """The last ten digits: "+91 98111 22233" and "098111 22233" are the same phone."""
    return re.sub(r"\D", "", phone or "")[-10:]


def same_person(stored: str, said: str) -> bool:
    """Whether the name said on the phone is the one on the booking. Only ever used together
    with the phone number, so a near match in spelling is enough ("Priya Shaw" for Shah)."""
    a, b = _name_words(stored), _name_words(said)
    if not a or not b:
        return False
    if difflib.SequenceMatcher(None, " ".join(a), " ".join(b)).ratio() >= 0.75:
        return True
    return any(difflib.SequenceMatcher(None, x, y).ratio() >= 0.8 for x in a[:1] for y in b)


days_in_words = _days_in_words

__all__ = [
    "ANYONE",
    "CalendarSettings",
    "ClosedDate",
    "Diary",
    "StaffMember",
    "choose",
    "days_in_words",
    "named",
    "phone_key",
    "same_person",
    "suited",
    "with_names_right",
]
