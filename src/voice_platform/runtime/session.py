"""CallSession: the agent runtime for one call.

Transport-agnostic: the LiveKit worker (Phase 3) feeds it caller text and speaks what it
returns; the test console and automated tests do the same with plain text. One session is
pinned to one agent version for its whole life.

Per caller turn:
  update counters -> classify yes/no -> ask the LLM -> run requested tools through the
  gateway -> ask again with results (bounded) -> guard the reply for speech -> decide on
  escalation / end of call.
Every failure path ends in something sensible to say. Internal errors are never spoken.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from voice_platform.agents.config_schema import AgentConfig, EscalationTrigger
from voice_platform.integrations.diary import with_names_right
from voice_platform.runtime.confirmation import is_affirmative
from voice_platform.runtime.emergency import emergency_reply, is_emergency
from voice_platform.runtime.knowledge import LOOKUP_TIMEOUT_S, Snippet, worth_looking_up
from voice_platform.runtime.llm import (
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMRequestError,
    LLMResponse,
    Message,
    ModelTier,
    StopReason,
    ToolResult,
    Usage,
)
from voice_platform.runtime.prompts import build_system_prompt
from voice_platform.runtime.speech import clean_transcript, to_speech
from voice_platform.runtime.state import ConversationState, EscalationStatus
from voice_platform.runtime.workflow import WorkflowRunner
from voice_platform.shared.logging import get_logger
from voice_platform.tools.base import ToolContext
from voice_platform.tools.gateway import CallToolCounters, Outcome, ToolGateway
from voice_platform.tools.registry import ToolRegistry

log = get_logger(__name__)

MAX_HISTORY_MESSAGES = 30
FALLBACK_TIER: dict[ModelTier, ModelTier | None] = {
    "deep": "balanced",
    "balanced": "fast",
    "fast": None,
}

SAY_TROUBLE = "Sorry, I'm having a little trouble on my end."
# Only what can be kept without the model: a transfer if there is a number, never a message.
SAY_OFFER_PERSON = "I can connect you with someone who can help."
SAY_TRY_AGAIN = "Could you say that again?"
SAY_GOODBYE_TROUBLE = (
    "I'm sorry, our system is having trouble right now. "
    "Please call back in a little while. Goodbye."
)
MAX_TURNS_WITHOUT_MODEL = 3  # in a row; after that, say so and end the call
SAY_CANT_HELP = "I'm sorry, I can't help with that. Is there anything else I can do for you?"
SAY_TRANSFER = "Okay, I'll put you through to someone now."
SAY_REPROMPT = "Are you still there?"
SAY_GOODBYE_SILENCE = "I haven't heard anything, so I'll let you go. Thanks for calling. Goodbye."
SAY_GOODBYE_TIME = "I'm sorry, we've reached the time limit for this call. Thanks for calling."
SAY_DIDNT_CATCH = "Sorry, I didn't catch that. Could you say it again?"
# A promise to do something "in a moment" leaves the caller waiting for nothing: the turn
# ends when the agent stops talking.
_PROMISE = re.compile(
    r"\b(one moment|just a moment|a moment please|hold on|bear with me|let me (check|see|"
    r"look|book|find)|i'?ll (check|look|book) (that|it|now|for you)|i'?ll connect you)\b",
    re.IGNORECASE,
)


# The model's own promise and this are shown to it once, so it goes on to the answer. (Being
# told "answer now" in the instructions made the local model promise again.)
_GO_AHEAD = Message(role="user", text="Okay, go ahead, I'm listening.")


def _only_a_promise(text: str) -> bool:
    """ "Sure, let me check that for you." and nothing else."""
    return len(text) < 90 and "?" not in text and bool(_PROMISE.search(text))


class TurnAction(StrEnum):
    CONTINUE = "continue"  # keep listening
    TRANSFER = "transfer"  # hand the call to a person (runtime asks telephony to transfer)
    END_CALL = "end_call"  # say the reply, then hang up


@dataclass(frozen=True)
class Handoff:
    """What the human receives so the caller doesn't repeat themselves."""

    reason: str
    summary: str
    intent: str | None
    details: dict[str, str]
    customer: dict[str, str]
    actions: list[str]


@dataclass
class TurnMetrics:
    llm_calls: int = 0
    llm_latency_ms: float = 0.0
    tool_calls: int = 0
    tool_latency_ms: float = 0.0
    total_ms: float = 0.0
    usage: Usage = field(default_factory=Usage)


@dataclass
class TurnResult:
    say: str
    action: TurnAction = TurnAction.CONTINUE
    handoff: Handoff | None = None
    metrics: TurnMetrics = field(default_factory=TurnMetrics)
    events: list[dict[str, Any]] = field(default_factory=list)
    end_reason: str = "agent_ended_call"  # with END_CALL: why, as shown in the call list
    failed: bool = False  # with END_CALL: the call ended because something broke


@dataclass(frozen=True)
class SessionIdentity:
    organization_id: uuid.UUID
    agent_id: uuid.UUID
    agent_version_id: uuid.UUID
    agent_name: str
    call_id: str


def _add_usage(a: Usage, b: Usage) -> Usage:
    return Usage(
        a.input_tokens + b.input_tokens,
        a.output_tokens + b.output_tokens,
        a.cache_read_tokens + b.cache_read_tokens,
        a.cache_write_tokens + b.cache_write_tokens,
    )


# "Am I talking to a real person?", "are you a robot?". Not "can I talk to a real person?".
_ASKS_IF_HUMAN = re.compile(
    r"\b(are you|is this|am i (talking|speaking) (to|with)|you're)( really| actually| just)? "
    r"(an? |the )?(real |actual |live )?(person|human( being)?|robot|bot|machine|ai|a\.i\.|"
    r"computer|recording|automated \w+)\b",
    re.IGNORECASE,
)


def trim_history(messages: list[Message], limit: int = MAX_HISTORY_MESSAGES) -> list[Message]:
    """Keep the most recent messages without splitting a tool call from its results and
    without starting on an assistant turn. Older context lives on in the call state summary."""
    if len(messages) <= limit:
        return messages
    start = len(messages) - limit
    while start < len(messages):
        m = messages[start]
        if m.role == "user" and not m.tool_results:
            break
        start += 1
    return messages[start:]


class CallSession:
    def __init__(
        self,
        identity: SessionIdentity,
        config: AgentConfig,
        llm: LLMProvider,
        registry: ToolRegistry,
        gateway: ToolGateway,
        *,
        services: dict[str, Any] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        required_slots: list[str] | None = None,
        reply_budget_seconds: float | None = None,
    ) -> None:
        self.identity = identity
        self.config = config
        self._llm = llm
        self._gateway = gateway
        self._services = services or {}
        self._clock = clock
        self.state = ConversationState(required_slots=required_slots or [])
        self.history: list[Message] = []
        self._counters = CallToolCounters()
        self._emergencies = 0
        scheduling = self._services.get("scheduling")
        self._diary = scheduling.diary if scheduling is not None else None
        self._workflows = WorkflowRunner(
            config.workflows,
            gateway,
            self._counters,
            today=lambda: self._clock().astimezone(ZoneInfo(config.business.timezone)).date(),
            open_at=(
                (
                    lambda at: any(
                        r.open <= at < r.close
                        for ranges in config.business.hours.values()
                        for r in ranges
                    )
                )
                if config.business.hours
                else None
            ),
            staff=self._diary.settings.staff if self._diary is not None else (),
            english=config.language.startswith("en"),
            timezone=config.business.timezone,
        )
        self._reply_budget = reply_budget_seconds  # None: the provider's own limits only
        self._turns_without_model = 0
        self._silences = 0
        self._started_at: datetime | None = None
        # Tokens per model tier over the whole call, for costing when it ends.
        self.usage_by_tier: dict[str, Usage] = {}
        self.ended = False
        self._knowledge: list[Snippet] | None = None  # passages for the current turn
        self.tools, unavailable = registry.toolset(
            identity.organization_id, config.tools, always=["update_state"]
        )
        if unavailable:
            log.warning(
                "session.tools_unavailable",
                tools=unavailable,
                agent_version_id=str(identity.agent_version_id),
            )

    # ------------------------------------------------------------------ lifecycle

    def greeting(self, *, outbound: bool = False) -> TurnResult:
        """Spoken first: the hello, then the AI disclosure and recording notice, then the
        greeting's closing question ("Hi, thanks for calling Sunrise Cafe. Just so you know,
        I'm an AI assistant. This call is recorded. How can I help?"). Both notices are
        heard within the first seconds, before the caller says anything, and the call
        still sounds like a person picking up.
        `outbound`: the agent placed this call, so it introduces the business instead of
        thanking the person for calling."""
        self._started_at = self._clock()
        opening = self.config.greeting
        if outbound:
            opening = (
                self.config.outbound_greeting.strip()
                or f"Hi, this is {self.config.business.name} calling."
            )
        hello, question = _split_closing_question(opening.strip())
        parts = [
            hello,
            self.config.safety.ai_disclosure,
            self.config.safety.recording_notice,
            question,
        ]
        text = " ".join(p.strip() for p in parts if p.strip())
        # The conversation sent to the model must start with the caller, so the greeting is
        # carried in the call state instead of the message history.
        self.state.opening = opening
        return TurnResult(say=to_speech(text, max_chars=600), events=[{"type": "greeting"}])

    def _elapsed_s(self) -> float:
        if self._started_at is None:
            return 0.0
        return (self._clock() - self._started_at).total_seconds()

    def check_time_limit(self) -> TurnResult | None:
        """For the transport's timer: the goodbye to say once the call is too long."""
        if self.ended or self._elapsed_s() <= self.config.limits.max_call_seconds:
            return None
        self.ended = True
        return TurnResult(
            say=SAY_GOODBYE_TIME,
            action=TurnAction.END_CALL,
            events=[{"type": "call_time_limit"}],
            end_reason="call_time_limit",
        )

    async def handle_silence(self) -> TurnResult:
        """Called by the transport when the caller has said nothing for a while."""
        self._silences += 1
        if self._silences > self.config.limits.max_silence_reprompts:
            self.ended = True
            return TurnResult(
                say=SAY_GOODBYE_SILENCE,
                action=TurnAction.END_CALL,
                events=[{"type": "silence_timeout"}],
                end_reason="silence_timeout",
            )
        return TurnResult(say=SAY_REPROMPT, events=[{"type": "silence_reprompt"}])

    # ------------------------------------------------------------------ turns

    async def handle_user_turn(self, text: str) -> TurnResult:
        started = time.perf_counter()
        metrics = TurnMetrics()
        events: list[dict[str, Any]] = [{"type": "user_turn", "chars": len(text)}]
        text = clean_transcript(text.strip()[:2000])
        self._silences = 0

        if self.ended:
            return TurnResult(say="", action=TurnAction.END_CALL)
        if self._elapsed_s() > self.config.limits.max_call_seconds:
            self.ended = True
            return TurnResult(
                say=SAY_GOODBYE_TIME,
                action=TurnAction.END_CALL,
                events=[*events, {"type": "call_time_limit"}],
                end_reason="call_time_limit",
            )
        if not text:
            return TurnResult(say=SAY_DIDNT_CATCH, events=events)

        if self._diary is not None and self._diary.settings.staff:
            text = with_names_right(text, self._diary.settings.staff)
        self.state.turns += 1
        self.state.last_user_affirmed = is_affirmative(text)
        self.history.append(Message(role="user", text=text))
        number = self.config.safety.emergency_number
        if number and self._emergencies < 2 and is_emergency(text):
            # Decided and worded in code: nobody in danger waits for a model to think.
            self._emergencies += 1
            say = emergency_reply(number)
            self.history.append(Message(role="assistant", text=say))
            metrics.total_ms = (time.perf_counter() - started) * 1000
            events.append({"type": "emergency_advice"})
            return TurnResult(say=say, metrics=metrics, events=events)
        if _ASKS_IF_HUMAN.search(text):
            # The truth, always: a model may play along ("yes, you're talking to a person").
            say = self._what_i_am()
            self.history.append(Message(role="assistant", text=say))
            metrics.total_ms = (time.perf_counter() - started) * 1000
            events.append({"type": "said_ai"})
            return TurnResult(say=say, metrics=metrics, events=events)
        self._workflows.on_caller(self.state, text)

        self._knowledge = await self._look_up(text, events)
        said_so_far = len(self.history)
        try:
            reply = await self._reason(metrics, events)
        except Exception as exc:  # a bug must not leave the caller in silence
            log.exception("session.turn_failed", call_id=self.identity.call_id)
            events.append({"type": "turn_failed", "error": type(exc).__name__})
            # Drop the unfinished step: a tool request without its result is not valid history.
            del self.history[said_so_far:]
            reply = None
        result = self._finish_turn(reply, metrics, events)
        metrics.total_ms = (time.perf_counter() - started) * 1000
        return result

    def _what_i_am(self) -> str:
        if not self.config.language.startswith("en"):
            return self.config.safety.ai_disclosure.strip() or "AI assistant."
        say = f"I'm an AI assistant for {self.config.business.name}, not a person."
        question = self._workflows.question_due(self.state)
        if question:
            return f"{say} I can still help you with this. {question}"
        return f"{say} I can help you with most things, or pass a message on. What do you need?"

    async def _look_up(self, text: str, events: list[dict[str, Any]]) -> list[Snippet] | None:
        lookup = self._services.get("knowledge")
        if lookup is None or not self.config.knowledge_base_ids or not worth_looking_up(text):
            return None
        started = time.perf_counter()
        try:
            found: list[Snippet] = await asyncio.wait_for(
                lookup.lookup(text), timeout=LOOKUP_TIMEOUT_S
            )
        except Exception as exc:  # slow or failed search: answer without it, never stall
            events.append({"type": "knowledge_unavailable", "error": type(exc).__name__})
            return None
        events.append(
            {
                "type": "knowledge_search",
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "hits": len(found),
                "top_similarity": max((s.similarity for s in found), default=None),
            }
        )
        return found

    def opening_request(self) -> LLMRequest:
        """What the caller's first words will be sent with. A local model can read it while the
        greeting plays, so the first answer doesn't wait for that."""
        return self._request((Message(role="user", text="Hello"),))

    def _request(self, messages: tuple[Message, ...]) -> LLMRequest:
        llm_settings = self.config.advanced.llm
        return LLMRequest(
            system=build_system_prompt(
                self.config,
                self.identity.agent_name,
                self.state,
                self._clock(),
                self._knowledge,
                self._diary.facts() if self._diary is not None else "",
            ),
            messages=messages,
            tier=llm_settings.model,  # type: ignore[arg-type]
            effort=llm_settings.effort,
            max_output_tokens=llm_settings.max_output_tokens,
            tools=self._offered_tools(),
        )

    async def _reason(self, metrics: TurnMetrics, events: list[dict[str, Any]]) -> str | None:
        """LLM <-> tools loop. Returns the text to say, or None after a failure."""
        promise: tuple[Message, ...] = ()
        for _ in range(self.config.limits.max_tool_iterations_per_turn + 1):
            await self._workflows.advance(self._tool_context(), events)
            fixed = self._workflows.fixed_reply(self.state, events)
            if fixed is not None and self.history[-1].role == "user":
                self.history.append(Message(role="assistant", text=fixed))
                return fixed
            request = self._request((*trim_history(self.history), *promise))
            response = await self._complete(request, metrics, events)
            if response is None:
                return None
            if response.stop_reason is StopReason.REFUSAL:
                events.append({"type": "llm_refusal", "category": response.refusal_category})
                self.history.append(Message(role="assistant", text=SAY_CANT_HELP))
                return SAY_CANT_HELP
            if (
                not promise
                and not response.tool_calls
                and _only_a_promise(response.text)
                and not self._workflows.question_due(self.state)  # asked instead, see below
            ):
                promise = (response.as_message(), _GO_AHEAD)
                events.append({"type": "promise_retried"})
                continue
            promise = ()
            self.history.append(response.as_message())
            if response.stop_reason is StopReason.TOOL_USE and response.tool_calls:
                results = await self._run_tools(response, metrics, events)
                self.history.append(Message(role="user", tool_results=tuple(results)))
                if self._transfer_due() and self.config.language.startswith("en"):
                    # Nothing left to decide, and a small model may read the tool's answer out.
                    self.history.append(Message(role="assistant", text=SAY_TRANSFER))
                    return SAY_TRANSFER
                continue
            return response.text
        events.append({"type": "tool_iteration_limit"})
        return None

    async def _complete(
        self, request: LLMRequest, metrics: TurnMetrics, events: list[dict[str, Any]]
    ) -> LLMResponse | None:
        """One LLM call, falling back to a lighter tier if the provider is unavailable."""
        tier: ModelTier | None = request.tier
        deadline = None if self._reply_budget is None else time.monotonic() + self._reply_budget
        while tier is not None:
            attempt = replace(request, tier=tier)
            try:
                limit = None
                if deadline is not None:
                    limit = max(deadline - time.monotonic(), 0.0)
                    if FALLBACK_TIER[tier] is not None:
                        limit *= 0.6  # leave time for the next model
                response = await asyncio.wait_for(self._llm.complete(attempt), limit)
            except LLMRequestError as exc:
                log.error(
                    "session.llm_request_error", error=str(exc), call_id=self.identity.call_id
                )
                events.append({"type": "llm_error", "kind": "request"})
                return None
            except (LLMError, TimeoutError) as exc:
                log.warning("session.llm_unavailable", tier=tier, error=str(exc))
                events.append({"type": "llm_error", "kind": "unavailable", "tier": tier})
                tier = FALLBACK_TIER[tier]
                continue
            metrics.llm_calls += 1
            metrics.llm_latency_ms += response.latency_ms
            metrics.usage = _add_usage(metrics.usage, response.usage)
            self.usage_by_tier[tier] = _add_usage(
                self.usage_by_tier.get(tier, Usage()), response.usage
            )
            events.append(
                {
                    "type": "llm_response",
                    "tier": tier,
                    "stop": response.stop_reason.value,
                    "latency_ms": round(response.latency_ms, 1),
                    "tool_calls": [c.name for c in response.tool_calls],
                }
            )
            return response
        return None

    def _offered_tools(self) -> tuple[Any, ...]:
        reserved = self._workflows.reserved_tool(self.state)
        if reserved is None:
            return tuple(self.tools)
        return tuple(t for t in self.tools if t.name != reserved)

    def _tool_context(self) -> ToolContext:
        return ToolContext(
            organization_id=self.identity.organization_id,
            agent_id=self.identity.agent_id,
            agent_version_id=self.identity.agent_version_id,
            call_id=self.identity.call_id,
            config=self.config,
            state=self.state,
            services=self._services,
        )

    async def _run_tools(
        self, response: LLMResponse, metrics: TurnMetrics, events: list[dict[str, Any]]
    ) -> list[ToolResult]:
        # Sequential on purpose: tools may read and change call state.
        results: list[ToolResult] = []
        ctx = self._tool_context()
        for call in response.tool_calls:
            t0 = time.perf_counter()
            outcome = await self._gateway.execute(ctx, call, self._counters)
            elapsed = (time.perf_counter() - t0) * 1000
            metrics.tool_calls += 1
            metrics.tool_latency_ms += elapsed
            events.append(
                {
                    "type": "tool",
                    "name": call.name,
                    "outcome": outcome.outcome.value,
                    "latency_ms": round(elapsed, 1),
                }
            )
            if outcome.outcome in (Outcome.TIMEOUT, Outcome.ERROR, Outcome.INVALID_OUTPUT):
                self.state.consecutive_failures += 1
            results.append(outcome.result)
        return results

    def _finish_turn(
        self, reply: str | None, metrics: TurnMetrics, events: list[dict[str, Any]]
    ) -> TurnResult:
        triggers = set(self.config.escalation.triggers)
        if reply is None:
            self.state.consecutive_failures += 1
            self._turns_without_model += 1
            if self._turns_without_model >= MAX_TURNS_WITHOUT_MODEL:
                # Nobody to transfer to, or that failed too. Don't keep the caller going round.
                self.ended = True
                return TurnResult(
                    say=SAY_GOODBYE_TROUBLE,
                    action=TurnAction.END_CALL,
                    metrics=metrics,
                    events=[*events, {"type": "model_unavailable"}],
                    end_reason="model_unavailable",
                    failed=True,
                )
            person = self.config.escalation.enabled and self.config.escalation.transfer_number
            say = f"{SAY_TROUBLE} {SAY_OFFER_PERSON if person else SAY_TRY_AGAIN}"
            self.history.append(Message(role="assistant", text=say))
            if (
                EscalationTrigger.REPEATED_FAILURE in triggers
                and self.state.consecutive_failures >= 2
            ):
                self._request_escalation("repeated_failure")
        else:
            self._turns_without_model = 0
            say = to_speech(reply) or SAY_DIDNT_CATCH
            question = self._workflows.question_due(self.state)
            if question and _PROMISE.search(say):
                # The flow already has everything it needs checked in code; ask its question.
                say = question
                events.append({"type": "promise_replaced"})
            if reply.strip():
                self.state.consecutive_failures = 0
            readback = (
                self._workflows.say_due()
                or self._workflows.readback_due(self.state)
                or self._workflows.done_due(self.state, events)
            )
            pending = self.state.pending_confirmation
            if (
                readback is None
                and pending is not None
                and pending.requested_turn == self.state.turns
                and re.search(r"\bread (this|it|them) back\b", say, re.IGNORECASE)
            ):  # a small model recited the tool's instruction instead of following it
                readback = f"Just to confirm: {pending.readback}. Is that right?"
            if readback is not None:
                say = to_speech(readback)
                if self.history and self.history[-1].role == "assistant":
                    self.history[-1] = Message(role="assistant", text=say)
                events.append({"type": "workflow_readback"})

        action = TurnAction.CONTINUE
        handoff = None
        if self._transfer_due():
            self.state.escalation = EscalationStatus.IN_PROGRESS
            action = TurnAction.TRANSFER
            handoff = self.handoff()
            events.append({"type": "transfer_requested", "reason": handoff.reason})
        return TurnResult(say=say, action=action, handoff=handoff, metrics=metrics, events=events)

    def _transfer_due(self) -> bool:
        return bool(
            self.state.escalation is EscalationStatus.REQUESTED
            and self.config.escalation.enabled
            and self.config.escalation.transfer_number
        )

    def _request_escalation(self, reason: str) -> None:
        if self.state.escalation is EscalationStatus.NONE:
            self.state.escalation = EscalationStatus.REQUESTED
            self.state.escalation_reason = reason

    def handoff(self) -> Handoff:
        s = self.state
        known = ", ".join(f"{k}: {v}" for k, v in sorted(s.slots.items())) or "no details yet"
        return Handoff(
            reason=s.escalation_reason or "caller_requests_human",
            summary=f"Caller wants: {s.intent or 'unknown'}. Collected: {known}.",
            intent=s.intent,
            details=dict(s.slots),
            customer=dict(s.customer),
            actions=[f"{a.tool}: {a.status}" for a in s.actions],
        )


def _split_closing_question(opening: str) -> tuple[str, str]:
    """("Hi, thanks for calling X.", "How can I help?") from a greeting that ends with a
    question. A greeting that is only a question, or has none, stays whole."""
    sentences = re.split(r"(?<=[.!?])\s+", opening)
    if len(sentences) > 1 and sentences[-1].endswith("?"):
        return " ".join(sentences[:-1]), sentences[-1]
    return opening, ""
