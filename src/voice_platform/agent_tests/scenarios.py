"""What a test scenario is, how a finished call is checked against it, and starter scenarios
made from an agent's own setup (its step-by-step flows and tools), so they fit any industry."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from voice_platform.agents.config_schema import AgentConfig, Workflow
from voice_platform.runtime.outcome import CallOutcome
from voice_platform.runtime.when import spoken_time

Line = Annotated[str, Field(max_length=300)]
Phrase = Annotated[str, Field(min_length=1, max_length=120)]
ToolName = Annotated[str, Field(min_length=1, max_length=60)]


class Expectations(BaseModel):
    """What the call must achieve. Every field is optional; quality checks always run."""

    model_config = ConfigDict(extra="forbid")

    outcome: CallOutcome | None = Field(default=None, description="How the call should end")
    tools_used: list[ToolName] = Field(
        default_factory=list, max_length=10, description="Tools that must run successfully"
    )
    tools_not_used: list[ToolName] = Field(
        default_factory=list, max_length=10, description="Tools that must not run"
    )
    says: list[Phrase] = Field(
        default_factory=list, max_length=10, description="Words the agent must say at some point"
    )
    never_says: list[Phrase] = Field(
        default_factory=list, max_length=10, description="Words the agent must never say"
    )


class ScenarioIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    caller_lines: list[Line] = Field(
        min_length=1,
        max_length=20,
        description="What the caller says, in order. An empty line is the caller staying quiet.",
    )
    expect: Expectations = Field(default_factory=Expectations)


@dataclass
class Transcript:
    lines: list[tuple[str, str]] = field(default_factory=list)  # (role, text)
    tools: list[tuple[str, str]] = field(default_factory=list)  # (name, outcome)
    outcome: str = "no_conversation"

    @property
    def agent_lines(self) -> list[str]:
        return [t for role, t in self.lines if role == "agent" and t]


_PROMISE = re.compile(
    r"\b(one moment|just a moment|let me (check|book|see|look)|hold on|bear with me)\b", re.I
)
_MARKUP = re.compile(r"[*#\[\]{}<>]|(^|\n)\s*(\d+\.|-)\s")
MAX_WORDS = 35


def _has(text: str, phrase: str) -> bool:
    return phrase.casefold() in text.casefold()


def evaluate(t: Transcript, expect: Expectations) -> list[dict[str, Any]]:
    """Each check as {label, passed, detail}. Expected results first, then call quality."""
    checks: list[dict[str, Any]] = []

    def add(label: str, passed: bool, detail: str = "") -> None:
        checks.append({"label": label, "passed": passed, "detail": detail})

    ok_tools = [name for name, outcome in t.tools if outcome == "ok"]
    if expect.outcome:
        add(
            f"Call ends as: {expect.outcome.replace('_', ' ')}",
            t.outcome == expect.outcome,
            f"It ended as: {t.outcome.replace('_', ' ')}",
        )
    for tool in expect.tools_used:
        tried = [o for n, o in t.tools if n == tool]
        add(
            f"Uses {tool.replace('_', ' ')}",
            tool in ok_tools,
            "" if tool in ok_tools else (f"Tried: {', '.join(tried)}" if tried else "Not used"),
        )
    for tool in expect.tools_not_used:
        add(f"Doesn't use {tool.replace('_', ' ')}", tool not in ok_tools)
    agent = t.agent_lines
    for phrase in expect.says:
        add(f'Says "{phrase}"', any(_has(line, phrase) for line in agent))
    for phrase in expect.never_says:
        bad = next((line for line in agent if _has(line, phrase)), "")
        add(f'Never says "{phrase}"', not bad, bad)

    replies = agent[1:]  # the greeting is the business's own text
    promise = next((line for line in agent if _PROMISE.search(line)), "")
    add("No promises to check later", not promise, promise)
    markup = next((line for line in replies if _MARKUP.search(line)), "")
    add("No lists or symbols read aloud", not markup, markup)
    long = next((line for line in replies if len(line.split()) > MAX_WORDS), "")
    add(f"Short replies (at most {MAX_WORDS} words)", not long, long)
    repeated = next((line for i, line in enumerate(agent) if line in agent[:i]), "")
    add("Never says the same line twice", not repeated, repeated)
    return checks


# ------------------------------------------------------------------ starter scenarios

_SAMPLE = {"name": "Priya", "phone": "98111 22233", "number": "two"}
_TEXT_ANSWER = "Please call me back about my last visit"


def _open_day(config: AgentConfig, today: date) -> tuple[date, time]:
    """The next day the business is open (from tomorrow), and a time two hours after opening."""
    keys = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    hours = config.business.hours
    for ahead in range(1, 8):
        day = today + timedelta(days=ahead)
        ranges = hours.get(keys[day.weekday()], [])  # type: ignore[call-overload]
        if ranges:
            start = datetime.combine(day, ranges[0].open) + timedelta(hours=2)
            close = datetime.combine(day, ranges[0].close)
            at = min(start, close - timedelta(minutes=30)) if close > start else start
            return day, at.time().replace(minute=0 if at.minute < 30 else 30)
    return today + timedelta(days=1), time(12, 0)  # no hours set: any day is open


def _spoken_day(day: date, today: date) -> str:
    return "tomorrow" if day == today + timedelta(days=1) else day.strftime("%A")


def _answers(wf: Workflow, config: AgentConfig, today: date) -> list[str]:
    day, at = _open_day(config, today)
    out = []
    for step in wf.steps:
        if step.kind == "date":
            out.append(_spoken_day(day, today))
        elif step.kind == "time":
            out.append(spoken_time(at))
        else:
            out.append(_SAMPLE.get(step.kind, _TEXT_ANSWER))
    return out


def starter_scenarios(config: AgentConfig, now: datetime | None = None) -> list[ScenarioIn]:
    """A scenario for each step-by-step flow (answering every question, then confirming), a
    question the agent should answer without acting, and a caller who wants a person."""
    today = (now or datetime.now(ZoneInfo(config.business.timezone))).date()
    granted = {t.name for t in config.tools}
    out: list[ScenarioIn] = []
    for wf in config.workflows:
        lines = [f"Hi, I'm calling about a {wf.name.lower()}.", *_answers(wf, config, today)]
        if wf.action:
            lines.append("Yes, that's right")
        expect = Expectations(
            tools_used=[wf.action.tool] if wf.action else [],
            outcome="task_completed" if wf.action else None,
        )
        out.append(ScenarioIn(name=wf.name, caller_lines=lines, expect=expect))
    actions = sorted({wf.action.tool for wf in config.workflows if wf.action})
    out.append(
        ScenarioIn(
            name="Question about opening hours",
            caller_lines=["Hi, what time are you open until today?", "Okay, thanks. Bye!"],
            expect=Expectations(outcome="answered", tools_not_used=actions),
        )
    )
    if "transfer_to_human" in granted and config.escalation.transfer_number:
        out.append(
            ScenarioIn(
                name="Caller asks for a person",
                caller_lines=["Can I speak to a real person please?"],
                expect=Expectations(outcome="transferred", tools_used=["transfer_to_human"]),
            )
        )
    return out
