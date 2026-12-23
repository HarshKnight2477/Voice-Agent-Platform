"""Runs one scenario through the real call logic (the same CallSession a phone call uses), with
a scripted caller in place of speech, and a sandbox in place of the business's systems.

The sandbox keeps tests from touching anything real: bookings go into an in-memory diary
that follows the agent's opening hours, messages and confirmations are only recorded, and the
business's own tools and connected apps are not offered. Knowledge bases are read as usual.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time
from typing import Any

from voice_platform.agent_tests.scenarios import Expectations, Transcript, evaluate
from voice_platform.agents.config_schema import AgentConfig, DayHours
from voice_platform.integrations.diary import (
    DAY_KEYS,
    CalendarSettings,
    Diary,
    phone_key,
    same_person,
)
from voice_platform.integrations.native_calendar import days_to_try, nearest
from voice_platform.integrations.ports import (
    BookingConfirmation,
    BookingRequest,
    IntegrationError,
    MessageReceipt,
    OutgoingMessage,
    Slot,
    SlotQuery,
)
from voice_platform.runtime.llm import LLMProvider, Usage
from voice_platform.runtime.outcome import call_outcome
from voice_platform.runtime.session import CallSession, SessionIdentity, TurnAction, TurnResult
from voice_platform.tools.base import ToolContext
from voice_platform.tools.catalog import PLATFORM_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.registry import ToolRegistry


class SandboxCalendar:
    """The business's own booking rules (diary.py) over a diary that starts empty and is
    thrown away afterwards. With no opening hours set, every day is open all day."""

    def __init__(
        self,
        config: AgentConfig,
        settings: CalendarSettings | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not config.business.hours:
            all_day = [DayHours(open=time(0, 0), close=time(23, 59))]
            business = config.business.model_copy(
                update={"hours": dict.fromkeys(DAY_KEYS, all_day)}
            )
            config = config.model_copy(update={"business": business})
        settings = settings or CalendarSettings()
        self.diary = Diary(config, replace(settings, max_party_size=500), clock)
        self.booked: dict[str, BookingConfirmation] = {}

    async def find_slots(self, query: SlotQuery, limit: int = 4) -> list[Slot]:
        self.diary.check_window(query.day)
        free = self.diary.free(list(self.booked.values()), query)
        return nearest(free, query.day, query.preferred_time, self.diary)[:limit]

    async def next_free(self, query: SlotQuery, limit: int = 2) -> list[Slot]:
        out: list[Slot] = []
        for day in days_to_try(self.diary, query):
            found = await self.find_slots(replace(query, day=day), limit=1)
            out += found
            if len(out) >= limit:
                break
        return out

    async def find_bookings(self, customer_name: str, phone: str) -> list[BookingConfirmation]:
        return sorted(
            (
                b
                for b in self.booked.values()
                if phone_key(b.customer_phone) == phone_key(phone)
                and same_person(b.customer_name, customer_name)
            ),
            key=lambda b: b.starts_at,
        )

    async def book(self, request: BookingRequest) -> BookingConfirmation:
        start = request.starts_at.astimezone(self.diary.tz)
        person = self.diary.someone_for(
            list(self.booked.values()), request.kind, start, request.party_size, request.staff
        )
        ref = f"T{len(self.booked) + 1:04d}"
        self.booked[ref] = BookingConfirmation(
            reference=ref,
            starts_at=start,
            ends_at=start + self.diary.length(request.kind, person),
            party_size=request.party_size,
            customer_name=request.customer_name,
            kind=request.kind,
            customer_phone=request.customer_phone,
            staff=person.name if person else "",
        )
        return self.booked[ref]

    async def lookup(self, reference: str) -> BookingConfirmation:
        found = self.booked.get(reference.strip().upper())
        if found is None:
            raise IntegrationError("not_found", "No booking with that reference.")
        return found

    async def cancel(self, reference: str, customer_name: str) -> BookingConfirmation:
        return self.booked.pop((await self.lookup(reference)).reference)

    async def reschedule(
        self, reference: str, customer_name: str, new_start: datetime
    ) -> BookingConfirmation:
        old = await self.lookup(reference)
        others = [b for b in self.booked.values() if b.reference != old.reference]
        start = new_start.astimezone(self.diary.tz)
        person = self.diary.someone_for(others, old.kind, start, old.party_size, old.staff)
        self.booked[old.reference] = replace(
            old, starts_at=start, ends_at=start + self.diary.length(old.kind, person)
        )
        return self.booked[old.reference]


@dataclass
class SandboxOutbox:
    """Caller messages and confirmations, recorded instead of saved or sent."""

    messages: list[dict[str, str]] = field(default_factory=list)
    sent: list[OutgoingMessage] = field(default_factory=list)

    async def save(self, ctx: ToolContext, message: dict[str, str]) -> str:
        self.messages.append(message)
        return f"M{len(self.messages):03d}"

    def channels(self) -> list[str]:
        return ["sms", "email"]

    async def send(self, message: OutgoingMessage) -> MessageReceipt:
        self.sent.append(message)
        return MessageReceipt("test", None, "sent")


class _NoAudit:
    async def record(self, record: Any) -> None:
        return None


@dataclass
class ScenarioResult:
    name: str
    passed: bool
    transcript: Transcript
    checks: list[dict[str, Any]]
    input_tokens: int = 0
    output_tokens: int = 0
    usage_by_tier: dict[str, Usage] = field(default_factory=dict)

    def as_json(self, scenario_id: uuid.UUID | None) -> dict[str, Any]:
        return {
            "scenario_id": str(scenario_id) if scenario_id else None,
            "name": self.name,
            "passed": self.passed,
            "outcome": self.transcript.outcome,
            "lines": [{"role": r, "text": t} for r, t in self.transcript.lines],
            "tools": [{"name": n, "outcome": o} for n, o in self.transcript.tools],
            "checks": self.checks,
        }


async def run_scenario(
    config: AgentConfig,
    llm: LLMProvider,
    *,
    name: str,
    caller_lines: list[str],
    expect: Expectations,
    identity: SessionIdentity,
    knowledge: Any | None = None,
    calendar: CalendarSettings | None = None,
    booked: list[BookingRequest] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> ScenarioResult:
    registry = ToolRegistry(PLATFORM_TOOLS)
    outbox = SandboxOutbox()
    diary = SandboxCalendar(config, calendar, clock)
    for request in booked or ():
        await diary.book(request)
    services: dict[str, Any] = {
        "scheduling": diary,
        "message_sink": outbox,
        "messaging": outbox,
    }
    if knowledge is not None:
        services["knowledge"] = knowledge
    session = CallSession(
        identity,
        config,
        llm,
        registry,
        ToolGateway(registry, _NoAudit()),
        services=services,
        clock=clock or (lambda: datetime.now(UTC)),
    )
    t = Transcript()
    tokens = [0, 0]
    transferred = False

    def take(result: TurnResult) -> None:
        nonlocal transferred
        t.lines.append(("agent", result.say))
        for e in result.events:  # tools the model called, and step-by-step flow actions
            if e.get("type") == "tool":
                t.tools.append((str(e.get("name")), str(e.get("outcome"))))
            elif e.get("type") == "workflow_action" and e.get("tool"):
                t.tools.append((str(e["tool"]), str(e.get("outcome"))))
        tokens[0] += result.metrics.usage.input_tokens
        tokens[1] += result.metrics.usage.output_tokens
        transferred |= result.action is TurnAction.TRANSFER

    take(session.greeting())
    for line in caller_lines:
        if session.ended or transferred:
            break
        t.lines.append(("caller", line))
        take(await (session.handle_user_turn(line) if line.strip() else session.handle_silence()))
    t.outcome = call_outcome(session.state, transferred=transferred)
    checks = evaluate(t, expect)
    passed = all(c["passed"] for c in checks)
    return ScenarioResult(
        name, passed, t, checks, tokens[0], tokens[1], dict(session.usage_by_tier)
    )
