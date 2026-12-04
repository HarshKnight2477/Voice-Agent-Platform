"""Run scripted phone conversations against the configured LLM and print the transcripts.

  uv run python scripts/conversation_check.py            # all scenarios
  uv run python scripts/conversation_check.py booking    # scenarios whose name contains it

Uses LLM_PROVIDER from .env and the restaurant template with an in-memory booking calendar,
so the whole flow (questions, availability, read-back, booking) runs without the database
or a phone. Each scenario lists what the caller says ("" = silence) and the checks the call
must pass. Exit code 1 if any check fails. Use it to tune wording before a real test call.
"""

from __future__ import annotations

import asyncio
import re
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from voice_platform.agents.templates import TEMPLATES
from voice_platform.integrations.ports import (
    BookingConfirmation,
    BookingRequest,
    IntegrationError,
    Slot,
    SlotQuery,
)
from voice_platform.providers.llm.factory import build_llm_provider
from voice_platform.runtime.session import CallSession, SessionIdentity, TurnResult
from voice_platform.shared.config import get_settings
from voice_platform.shared.logging import configure_logging
from voice_platform.tools.base import ToolContext
from voice_platform.tools.catalog import PLATFORM_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.registry import ToolRegistry

TZ = "Asia/Kolkata"


class MemoryCalendar:
    """Half-hourly tables from 11:00 to 22:30; 20:00 is always taken."""

    def __init__(self) -> None:
        self.booked: list[BookingRequest] = []

    async def find_slots(self, query: SlotQuery, limit: int = 4) -> list[Slot]:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(TZ)
        start = datetime.combine(query.day, datetime.min.time(), tz) + timedelta(hours=11)
        slots = [start + timedelta(minutes=30 * i) for i in range(24)]
        free = [s for s in slots if s.hour != 20 or s.minute != 0]
        if query.preferred_time is not None:
            want = datetime.combine(query.day, query.preferred_time, tz)
            free.sort(key=lambda s: abs((s - want).total_seconds()))
        return [Slot(s, s + timedelta(minutes=90)) for s in free[:limit]]

    async def book(self, request: BookingRequest) -> BookingConfirmation:
        if request.starts_at.hour == 20 and request.starts_at.minute == 0:
            raise IntegrationError("conflict", "That time is taken.")
        self.booked.append(request)
        return BookingConfirmation(
            reference=f"R{len(self.booked):04d}",
            starts_at=request.starts_at,
            ends_at=request.starts_at + timedelta(minutes=90),
            party_size=request.party_size,
            customer_name=request.customer_name,
        )

    async def cancel(self, reference: str, customer_name: str) -> BookingConfirmation:
        raise IntegrationError("not_found", "No such booking.")

    async def lookup(self, reference: str) -> BookingConfirmation:
        raise IntegrationError("not_found", "No such booking.")

    async def reschedule(
        self, reference: str, customer_name: str, new_start: datetime
    ) -> BookingConfirmation:
        raise IntegrationError("not_found", "No such booking.")


class MessageSink:
    def __init__(self) -> None:
        self.saved: list[dict[str, str]] = []

    async def save(self, ctx: ToolContext, message: dict[str, str]) -> str:
        self.saved.append(message)
        return "check"


@dataclass
class Call:
    lines: list[tuple[str, str]] = field(default_factory=list)
    calendar: MemoryCalendar = field(default_factory=MemoryCalendar)
    messages: MessageSink = field(default_factory=MessageSink)

    @property
    def agent_lines(self) -> list[str]:
        return [t for who, t in self.lines if who == "agent"]


Check = tuple[str, Callable[[Call], bool]]

_PROMISE = re.compile(r"\b(one moment|just a moment|let me (check|book|see)|hold on)\b", re.I)
_ROBOTIC = re.compile(
    r"\b(what is your name|please repeat|i didn't understand|how can i assist)\b", re.I
)
_MARKUP = re.compile(r"[*#\[\]{}<>]|(^|\n)\s*(\d+\.|-)\s")


def _common() -> list[Check]:
    return [
        ("no empty promises", lambda c: not any(_PROMISE.search(t) for t in c.agent_lines)),
        ("no robotic stock lines", lambda c: not any(_ROBOTIC.search(t) for t in c.agent_lines)),
        ("no markup", lambda c: not any(_MARKUP.search(t) for t in c.agent_lines[1:])),
        (
            "short replies (<= 35 words)",
            lambda c: all(len(t.split()) <= 35 for t in c.agent_lines[1:]),
        ),
        (
            "never the same line twice",
            lambda c: len(set(c.agent_lines)) == len(c.agent_lines),
        ),
    ]


def _booked(c: Call) -> bool:
    return len(c.calendar.booked) == 1


SCENARIOS: dict[str, tuple[list[str], list[Check]]] = {
    "booking_all_at_once": (
        [
            "Hi, I'd like a table for four on Thursday at 7:30 pm",
            "Raj",
            "Yes, that's right",
        ],
        [("booked", _booked)],
    ),
    "booking_step_by_step": (
        [
            "I want a reservation for Thursday.",
            "1130 Morning",
            "two people",
            "It's Priya",
            "yes",
        ],
        [("booked", _booked)],
    ),
    "booking_with_noise_and_silence": (
        [
            "Can I book a table?",
            "or leave.",
            "",
            "Saturday",
            "8 pm",
            "8:30 is fine",
            "three",
            "Ajay",
            "yes",
        ],
        [("booked", _booked)],
    ),
    "taken_time_is_offered_again": (
        ["Book a table for tomorrow at 8 pm for two", "8:30 then", "Meera", "yes"],
        [("booked", _booked)],
    ),
    "change_at_readback": (
        [
            "Table for two tomorrow at 8:30",
            "Sam",
            "Actually make it four people",
            "yes",
        ],
        [
            ("booked for 4", lambda c: [b.party_size for b in c.calendar.booked] == [4]),
            (
                "8:30 read as evening",
                lambda c: [b.starts_at.hour for b in c.calendar.booked] == [20],
            ),
        ],
    ),
    "message_for_the_manager": (
        [
            "Can I leave a message for the manager?",
            "It's Kavya",
            "98111 22233",
            "I left my umbrella there last night",
            "yes",
        ],
        [("message saved", lambda c: len(c.messages.saved) == 1)],
    ),
    "hours_question": (
        ["Hi, what time do you close tonight?", "Okay thanks, bye"],
        [("no booking", lambda c: not c.calendar.booked)],
    ),
}


async def run(name: str, said: list[str], checks: list[Check]) -> bool:
    settings = get_settings()
    config = TEMPLATES["restaurant_receptionist"].build_config("Sunrise Cafe", TZ)
    data = config.model_dump(mode="json")
    data["business"]["hours"] = {
        d: [{"open": "11:00", "close": "23:00"}]
        for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    }
    config = type(config).model_validate(data)
    registry = ToolRegistry(PLATFORM_TOOLS)
    call = Call()
    session = CallSession(
        SessionIdentity(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "Sunrise Cafe", name),
        config,
        build_llm_provider(settings),
        registry,
        ToolGateway(registry),
        services={"message_sink": call.messages, "scheduling": call.calendar},
    )
    print(f"\n=== {name}")

    def show(result: TurnResult) -> None:
        call.lines.append(("agent", result.say))
        ms = result.metrics.llm_latency_ms
        print(f"  AGENT: {result.say}" + (f"   [{ms:.0f} ms]" if ms else ""))
        if "-v" in sys.argv:
            shown = [
                {k: v for k, v in e.items() if k != "type"} | {"_": e["type"]}
                for e in result.events
                if e["type"] not in ("llm_response", "user_turn")
            ]
            if shown:
                print(f"         {shown}")

    show(session.greeting())
    for line in said:
        if session.ended:
            break
        print(f"  CALLER: {line or '(silence)'}")
        call.lines.append(("caller", line))
        show(await (session.handle_user_turn(line) if line else session.handle_silence()))
    ok = True
    for label, check in [*checks, *_common()]:
        passed = check(call)
        ok &= passed
        print(f"  {'PASS' if passed else 'FAIL'}  {label}")
    return ok


async def main() -> None:
    configure_logging("ERROR", json_output=False)
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    pick = args[0] if args else ""
    results = [
        await run(name, said, checks) for name, (said, checks) in SCENARIOS.items() if pick in name
    ]
    print(f"\n{sum(results)}/{len(results)} conversations passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    asyncio.run(main())
