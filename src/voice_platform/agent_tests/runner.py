"""Runs one scenario through the real call logic (the same CallSession a phone call uses), with
a scripted caller in place of speech, and a sandbox in place of the business's systems.

The sandbox keeps tests from touching anything real: bookings go into an in-memory diary
that follows the agent's opening hours, messages and confirmations are only recorded, and the
business's own tools and connected apps are not offered. Knowledge bases are read as usual.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from voice_platform.agent_tests.scenarios import Expectations, Transcript, evaluate
from voice_platform.agents.config_schema import AgentConfig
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

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SLOT_MINUTES = 30


class SandboxCalendar:
    """A diary with every half hour free during opening hours (all day if none are set)."""

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._tz = ZoneInfo(config.business.timezone)
        self.booked: dict[str, BookingConfirmation] = {}

    def _slots(self, query: SlotQuery) -> list[datetime]:
        ranges = self._config.business.hours.get(_DAYS[query.day.weekday()], [])  # type: ignore[call-overload]
        if not self._config.business.hours:
            spans = [(datetime.min.time(), None)]
        else:
            spans = [(r.open, r.close) for r in ranges]
        out: list[datetime] = []
        for open_, close in spans:
            at = datetime.combine(query.day, open_, self._tz)
            end = datetime.combine(query.day, close, self._tz) if close else at + timedelta(days=1)
            while at < end:
                out.append(at)
                at += timedelta(minutes=SLOT_MINUTES)
        taken = {b.starts_at for b in self.booked.values()}
        return [s for s in out if s not in taken]

    async def find_slots(self, query: SlotQuery, limit: int = 4) -> list[Slot]:
        free = self._slots(query)
        if query.preferred_time is not None:
            want = datetime.combine(query.day, query.preferred_time, self._tz)
            free.sort(key=lambda s: abs((s - want).total_seconds()))
        return [Slot(s, s + timedelta(minutes=SLOT_MINUTES)) for s in free[:limit]]

    async def book(self, request: BookingRequest) -> BookingConfirmation:
        local = request.starts_at.astimezone(self._tz)
        free = self._slots(SlotQuery(kind=request.kind, day=local.date()))
        if local not in free:
            raise IntegrationError("conflict", "That time isn't available.")
        ref = f"T{len(self.booked) + 1:04d}"
        self.booked[ref] = BookingConfirmation(
            reference=ref,
            starts_at=local,
            ends_at=local + timedelta(minutes=SLOT_MINUTES),
            party_size=request.party_size,
            customer_name=request.customer_name,
            kind=request.kind,
            customer_phone=request.customer_phone,
        )
        return self.booked[ref]

    def _find(self, reference: str) -> BookingConfirmation:
        if reference not in self.booked:
            raise IntegrationError("not_found", "No booking with that reference.")
        return self.booked[reference]

    async def lookup(self, reference: str) -> BookingConfirmation:
        return self._find(reference)

    async def cancel(self, reference: str, customer_name: str) -> BookingConfirmation:
        return self.booked.pop(self._find(reference).reference)

    async def reschedule(
        self, reference: str, customer_name: str, new_start: datetime
    ) -> BookingConfirmation:
        old = self.booked.pop(self._find(reference).reference)
        try:
            return await self.book(
                BookingRequest(
                    kind=old.kind,
                    starts_at=new_start,
                    party_size=old.party_size,
                    customer_name=old.customer_name,
                    customer_phone=old.customer_phone,
                    service="",
                    notes="",
                    call_id=None,
                    idempotency_key="",
                )
            )
        except IntegrationError:
            self.booked[old.reference] = old
            raise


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
) -> ScenarioResult:
    registry = ToolRegistry(PLATFORM_TOOLS)
    outbox = SandboxOutbox()
    services: dict[str, Any] = {
        "scheduling": SandboxCalendar(config),
        "message_sink": outbox,
        "messaging": outbox,
    }
    if knowledge is not None:
        services["knowledge"] = knowledge
    session = CallSession(
        identity, config, llm, registry, ToolGateway(registry, _NoAudit()), services=services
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
