"""Deterministic workflows: code owns the order, the checks and the final action.

When the caller's goal (recorded by the agent through update_state) matches a workflow's
triggers, the runner takes over the structure of the conversation:
  1. it lists the workflow's details as required and tells the agent which one to ask next;
  2. it checks each answer (phone, number, date, time formats) and asks again if wrong;
  3. once everything is collected it proposes the action through the Tool Gateway, which
     reads the details back and waits for a clear "yes" on a later turn;
  4. after the yes, it runs the action itself (same gateway checks: permission, rules,
     limits, audit) and tells the agent the outcome to pass on.
The model still words every sentence; it never decides the steps or triggers the action.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date, time

from voice_platform.agents.config_schema import Workflow, WorkflowStep
from voice_platform.integrations.ports import BookingKind, IntegrationError, SlotQuery
from voice_platform.runtime.llm import ToolCall
from voice_platform.runtime.state import ConversationState
from voice_platform.runtime.when import parse_date, parse_time, spoken_time
from voice_platform.tools.base import ToolContext
from voice_platform.tools.gateway import CallToolCounters, Outcome, ToolGateway

_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,39})\}")
_PHONE = re.compile(r"^\+?[0-9][0-9 ()-]{6,18}[0-9]$")
_NUMBER = re.compile(r"^\d{1,6}$")
_TIME = re.compile(r"^([01]?\d|2[0-3])[:.]?([0-5]\d)?\s*(am|pm)?$|^(noon|midnight)$", re.I)
_WORD_NUMBERS = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve".split()
    )
}
_COUNT = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
# "for four", "party of 6", "3 people", "two of us": a head count said in passing. A number
# followed by a time word ("for 8 pm", "for 7:30") is a time, not a count.
_HEAD_COUNT = re.compile(
    rf"\b(?:table for|party of|for)\s+{_COUNT}\b(?!\s*(?::|\.\d|am\b|pm\b|o'?clock|baje))"
    rf"|\b{_COUNT}\s+(?:people|persons|guests|adults|pax|of us)\b",
    re.IGNORECASE,
)


def head_count(text: str) -> str | None:
    m = _HEAD_COUNT.search(text)
    if m is None:
        return None
    raw = (m[1] or m[2]).lower()
    return str(_WORD_NUMBERS[raw]) if raw in _WORD_NUMBERS else raw


def matches(workflow: Workflow, intent: str | None) -> bool:
    if not intent:
        return False
    goal = intent.lower()
    return any(t.lower() in goal or goal in t.lower() for t in workflow.triggers)


_CHANGE_WORDS = frozenset({"cancel", "change", "reschedule", "move", "modify", "postpone"})


def mentioned(workflow: Workflow, caller_text: str) -> bool:
    """The caller's own words name the task ("can someone call me back?"). Checked in code
    so a flow starts even if the model forgets to record the caller's goal. A request to
    cancel or change something never starts a flow that creates something."""
    said = " " + " ".join(re.findall(r"[a-z0-9']+", caller_text.lower())) + " "
    if set(said.split()) & _CHANGE_WORDS and not any(
        set(t.lower().split()) & _CHANGE_WORDS for t in workflow.triggers
    ):
        return False
    return any(
        f" {' '.join(re.findall(r'[a-z0-9]+', t.lower()))} " in said for t in workflow.triggers
    )


_SPOKEN_DIGITS = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "plus": "+",
}  # fmt: skip
_NAME_LEAD = re.compile(
    r"^(hi|hello|yes|yeah|ok|okay|sure)?[,.\s]*(my name is|my name's|name is|this is|i am|i'm|"
    r"it's|its|it is|call me)?\s*",
    re.IGNORECASE,
)


def extract(step: WorkflowStep, caller_text: str) -> str | None:
    """Pull the answer to the step's question out of what the caller just said."""
    text = caller_text.strip().strip(".!?")
    if step.kind == "phone":
        words = re.findall(r"[a-z]+|\+|\d+", text.lower())
        out: list[str] = []
        repeat = 1
        for w in words:
            if w in ("double", "triple"):
                repeat = 2 if w == "double" else 3
                continue
            piece = _SPOKEN_DIGITS.get(w, w if (w.isdigit() or w == "+") else "")
            out.append(piece * repeat if piece != "+" else piece)
            repeat = 1
        digits = "".join(out)
        return digits if len(digits.lstrip("+")) >= 7 else None
    if step.kind == "number":
        m = re.search(r"\d+", text)
        if m:
            return m.group(0)
        for w in re.findall(r"[a-z]+", text.lower()):
            if w in _WORD_NUMBERS:
                return str(_WORD_NUMBERS[w])
        return None
    if step.kind == "time":  # parsed (words or digits) by check_answer
        return text if len(text.split()) <= 12 else None
    if step.kind == "name":
        name = _NAME_LEAD.sub("", text).strip(" ,.")
        words = name.split()
        if 1 <= len(words) <= 4 and all(
            w.replace("-", "").replace("'", "").isalpha() for w in words
        ):
            return " ".join(w.capitalize() for w in words)
        return None
    if step.kind == "date":
        return text if len(text.split()) <= 8 else None
    return text or None


def check_answer(step: WorkflowStep, value: str, today: date | None = None) -> str | None:
    """Normalised value, or None if it doesn't look like the kind of answer asked for.
    Dates become YYYY-MM-DD and times HH:MM, so actions get exact values."""
    v = value.strip()
    if not v:
        return None
    if step.kind == "phone":
        return v if _PHONE.match(v) and len(re.sub(r"\D", "", v)) >= 7 else None
    if step.kind == "number":
        if v.lower() in _WORD_NUMBERS:
            return str(_WORD_NUMBERS[v.lower()])
        return v if _NUMBER.match(v) else None
    if step.kind == "time":
        at = parse_time(v)
        return at.strftime("%H:%M") if at else None
    if step.kind == "date":
        day = parse_date(v, today or date.today())
        return day.isoformat() if day else None
    if step.kind == "name":
        return v if 1 <= len(v) <= 100 and not any(ch.isdigit() for ch in v) else None
    return v


def _error_code(content: str) -> str | None:
    try:
        data = json.loads(content)
    except ValueError:
        return None
    return data.get("error") if isinstance(data, dict) else None


def render(template: str, slots: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: slots.get(m.group(1), ""), template)


class WorkflowRunner:
    def __init__(
        self,
        workflows: list[Workflow],
        gateway: ToolGateway,
        counters: CallToolCounters,
        today: Callable[[], date] = date.today,
        open_at: Callable[[time], bool] | None = None,
    ) -> None:
        self._workflows = {w.key: w for w in workflows}
        self._gateway = gateway
        self._counters = counters
        # The answer taken from the caller's own words this turn. It wins over whatever the
        # model records for the same detail in this turn (models mangle spoken numbers).
        self._captured: dict[str, str] = {}
        self._today = today
        self._open_at = open_at
        self._say_now: str | None = None
        self._checked: set[str] = set()
        # Dates, times and head counts taken from the caller's own words, for the whole call:
        # the model may not overwrite them later (it re-reads old turns and mangles numbers).
        self._heard: dict[str, str] = {}

    def active(self, state: ConversationState) -> Workflow | None:
        return self._workflows.get(state.workflow_key or "")

    def done_due(self, state: ConversationState, events: list[dict[str, object]]) -> str | None:
        """The flow's closing sentence, if it finished during this turn (fixed wording,
        so the caller hears exactly that it's done)."""
        wf = self.active(state)
        if wf is None or not any(e.get("type") == "workflow_done" for e in events):
            return None
        closing = wf.done_message.strip() or "That's all done."
        return f"{closing} Is there anything else I can help with?"

    def readback_due(self, state: ConversationState) -> str | None:
        """The confirmation question to say this turn, if the flow just asked for one.
        Worded by code, not the model: the caller must hear exactly what will be done."""
        pending = state.pending_confirmation
        if (
            state.workflow_status == "confirming"
            and pending is not None
            and pending.requested_turn == state.turns
        ):
            return f"Just to confirm: {pending.readback}. Is that right?"
        return None

    def reserved_tool(self, state: ConversationState) -> str | None:
        """The action tool of the running flow: the runtime calls it, so the model doesn't
        get it (otherwise it may call it early, with details it misheard)."""
        wf = self.active(state)
        if wf is None or wf.action is None or state.workflow_status == "unavailable":
            return None
        return wf.action.tool  # also after it ran: the model must not repeat it

    def on_caller(self, state: ConversationState, caller_text: str) -> None:
        """Called with each caller turn before the model runs: start a flow the caller
        asked for, and take their answer to the question the agent just asked."""
        self._captured = {}
        self._say_now = None
        wf = self.active(state)
        if wf is None:
            wf = next((w for w in self._workflows.values() if mentioned(w, caller_text)), None)
            if wf is not None and not state.intent:
                state.intent = wf.triggers[0]
            if wf is not None:  # "a table for Thursday at 8 pm": keep what they already said
                self._take_volunteered(wf, state, caller_text, skip=None)
            return
        if state.workflow_status == "confirming":  # "actually make it four people"
            self._take_volunteered(wf, state, caller_text, skip=None, replace=True)
            return
        if state.workflow_status != "collecting":
            return
        step = next((s for s in wf.steps if s.slot == state.workflow_awaiting), None)
        if step is not None and not state.slots.get(step.slot):
            value = extract(step, caller_text)
            clean = check_answer(step, value, self._today()) if value is not None else None
            if clean is not None and step.kind == "time":
                clean = self._within_hours(clean, caller_text)
            if clean is not None:
                self._captured[step.slot] = clean
                self._heard[step.slot] = clean
                state.slots = {**state.slots, step.slot: clean}
        self._take_volunteered(wf, state, caller_text, skip=step.slot if step else None)

    def _within_hours(self, clean: str, caller_text: str) -> str:
        """ "8:30" for a dinner table means 8:30 pm: when the caller didn't say am or pm and
        only the evening time falls in opening hours, take the evening time."""
        said = caller_text.lower().replace(".", "")
        if self._open_at is None or re.search(r"\b(am|pm|morning|evening|night)\b", said):
            return clean
        at = time.fromisoformat(clean)
        if at.hour < 12 and not self._open_at(at):
            later = time(at.hour + 12, at.minute)
            if self._open_at(later):
                return later.strftime("%H:%M")
        return clean

    async def _free_times(self, ctx: ToolContext, wf: Workflow, state: ConversationState) -> str:
        """Two free times near the one asked for, worded for speech ("7:30 pm or 8:30 pm"),
        or "" if they can't be found. Found in code so the agent never guesses them."""
        scheduling = ctx.services.get("scheduling")
        day = parse_date(str(state.slots.get("date", "")), self._today())
        if scheduling is None or day is None:
            return ""
        wanted = parse_time(str(state.slots.get("time", "")))
        size = str(state.slots.get("party_size", "1"))
        action = wf.action.tool if wf.action else ""
        kind: BookingKind = "appointment" if "appointment" in action else "reservation"
        try:
            slots = await scheduling.find_slots(
                SlotQuery(
                    kind=kind,
                    day=day,
                    preferred_time=wanted,
                    party_size=int(size) if size.isdigit() else 1,
                ),
                limit=3,
            )
        except IntegrationError:
            return ""
        times = [
            s.starts_at.time() for s in slots if wanted is None or s.starts_at.time() != wanted
        ][:2]
        return " or ".join(spoken_time(t) for t in times)

    def _take_volunteered(
        self,
        wf: Workflow,
        state: ConversationState,
        caller_text: str,
        *,
        skip: str | None,
        replace: bool = False,
    ) -> None:
        """Dates and times the caller gave before being asked ("Thursday at 11 am" while the
        agent asked for the day). Only clear dates and times are taken, so a short answer
        to another question is never mistaken for one."""
        for step in wf.steps:
            if step.slot == skip or (state.slots.get(step.slot) and not replace):
                continue
            clean: str | None = None
            if step.kind == "date":
                day = parse_date(caller_text, self._today())
                clean = day.isoformat() if day else None
            elif step.kind == "time":
                at = parse_time(caller_text, strict=True)
                clean = self._within_hours(at.strftime("%H:%M"), caller_text) if at else None
            elif step.kind == "number":
                clean = head_count(caller_text)
            if clean is not None and clean != state.slots.get(step.slot):
                self._captured[step.slot] = clean
                self._heard[step.slot] = clean
                state.slots = {**state.slots, step.slot: clean}

    def question_due(self, state: ConversationState) -> str | None:
        """The question the flow is waiting on, as written in its setup."""
        wf = self.active(state)
        if wf is None or state.workflow_status != "collecting":
            return None
        step = next((s for s in wf.steps if s.slot == state.workflow_awaiting), None)
        return step.question if step else None

    def say_due(self) -> str | None:
        """A sentence the flow worded itself this turn (a taken time and the free ones)."""
        return self._say_now

    async def _time_is_free(self, ctx: ToolContext, wf: Workflow, state: ConversationState) -> bool:
        """Check the chosen day and time in code as soon as both are known, so the agent
        never has to promise to "check" and the caller hears at once if it's taken."""
        key = f"{state.slots.get('date')} {state.slots.get('time')}"
        if key in self._checked or ctx.services.get("scheduling") is None:
            return True
        day = parse_date(str(state.slots.get("date", "")), self._today())
        at = parse_time(str(state.slots.get("time", "")))
        if day is None or at is None:
            return True
        try:
            size = str(state.slots.get("party_size", "1"))
            action = wf.action.tool if wf.action else ""
            kind: BookingKind = "appointment" if "appointment" in action else "reservation"
            slots = await ctx.services["scheduling"].find_slots(
                SlotQuery(
                    kind=kind,
                    day=day,
                    preferred_time=at,
                    party_size=int(size) if size.isdigit() else 1,
                ),
                limit=3,
            )
        except IntegrationError:
            return True  # can't tell; the booking itself checks again
        self._checked.add(key)
        return any(s.starts_at.time().replace(tzinfo=None) == at for s in slots)

    async def _offer_other_times(
        self, ctx: ToolContext, wf: Workflow, state: ConversationState
    ) -> None:
        taken = parse_time(str(state.slots.get("time", "")))
        free = await self._free_times(ctx, wf, state)
        state.slots = {k: v for k, v in state.slots.items() if k != "time"}
        self._heard.pop("time", None)
        state.pending_confirmation = None
        state.workflow_status = "collecting"
        state.workflow_awaiting = "time"
        gone = f"Sorry, {spoken_time(taken)} isn't free" if taken else "Sorry, that time isn't free"
        self._say_now = (
            f"{gone}. I can do {free}. Which would suit you better?"
            if free
            else f"{gone}. What other time would suit you?"
        )
        state.workflow_note = (
            f'Nothing is booked yet. You just told the caller: "{self._say_now}" Wait for '
            "their choice."
        )

    async def advance(self, ctx: ToolContext, events: list[dict[str, object]]) -> None:
        state = ctx.state
        wf = self.active(state)
        if wf is None:
            wf = next((w for w in self._workflows.values() if matches(w, state.intent)), None)
            if wf is None:
                return
            state.workflow_key = wf.key
            state.workflow_status = "collecting"
            state.required_slots = list(
                dict.fromkeys([*state.required_slots, *(s.slot for s in wf.steps)])
            )
            events.append({"type": "workflow_started", "workflow": wf.key})
        if state.workflow_status in ("done", "unavailable"):
            return
        if self._captured:
            state.slots = {**state.slots, **self._captured}
        kinds = {s.slot: s.kind for s in wf.steps}
        for slot, heard in self._heard.items():
            if kinds.get(slot) in ("date", "time", "number") and state.slots.get(slot) != heard:
                state.slots = {**state.slots, slot: heard}

        # Check answers in step order; ask again for anything that doesn't fit.
        for step in wf.steps:
            raw = state.slots.get(step.slot)
            if raw is None:
                continue
            clean = check_answer(step, raw, self._today())
            if clean is None:
                state.slots = {k: v for k, v in state.slots.items() if k != step.slot}
                events.append({"type": "workflow_invalid_answer", "slot": step.slot})
            elif clean != raw:
                state.slots = {**state.slots, step.slot: clean}

        if (
            state.workflow_status == "collecting"
            and state.slots.get("date")
            and state.slots.get("time")
            and not await self._time_is_free(ctx, wf, state)
        ):
            await self._offer_other_times(ctx, wf, state)
            events.append({"type": "workflow_time_taken"})
            return

        missing = [s for s in wf.steps if not state.slots.get(s.slot)]
        asked_before = state.workflow_awaiting
        state.workflow_awaiting = missing[0].slot if missing else None
        if missing:
            state.workflow_status = "collecting"
            invalid = any(
                e.get("type") == "workflow_invalid_answer" and e.get("slot") == missing[0].slot
                for e in events
            )
            retry = invalid or (asked_before == missing[0].slot and not self._captured)
            how = (
                "You didn't get a usable answer to it last time, so say briefly what you "
                "missed and ask in different words."
                if retry
                else "If the caller just gave you a detail, start with one short word of "
                "acknowledgement that varies (Great, Lovely, Perfect, Got it), never "
                "'Thanks for ...'."
            )
            state.workflow_note = (
                f'You are taking the caller through "{wf.name}". Next question, reworded '
                f"naturally in one short sentence: {missing[0].question} {how} Speak only "
                "the sentence itself. Their answers are recorded automatically; don't call "
                "any tool for them."
            )
            return

        if wf.action is None:
            self._finish(state, wf, "All details are collected.", events)
            return

        pending = state.pending_confirmation
        if (
            state.workflow_status == "confirming"
            and pending is not None
            and pending.requested_turn == state.turns
        ):
            return  # already read back this turn; wait for the caller's answer
        args = {k: render(v, state.slots) for k, v in wf.action.arguments.items()}
        result = await self._gateway.execute(
            ctx, ToolCall(id=f"workflow-{wf.key}", name=wf.action.tool, arguments=args),
            self._counters,
        )  # fmt: skip
        events.append(
            {
                "type": "workflow_action",
                "workflow": wf.key,
                "tool": wf.action.tool,
                "outcome": result.outcome.value,
            }
        )
        if result.outcome is Outcome.CONFIRMATION_REQUIRED:
            state.workflow_status = "confirming"
            state.workflow_note = (
                f'All details for "{wf.name}" are collected. Read them back exactly as listed '
                "under 'Waiting for the caller to confirm' and ask if that's right. If they "
                "change something, record the new detail with update_state."
            )
        elif result.outcome is Outcome.OK:
            self._finish(state, wf, f"Done. Result: {result.result.content[:300]}", events)
        elif (
            result.outcome is Outcome.FAILED
            and _error_code(result.result.content)
            in (
                "conflict",
                "invalid",
            )
            and any(s.slot == "time" for s in wf.steps)
        ):
            # The time isn't free (or isn't bookable): offer others, keep the rest.
            await self._offer_other_times(ctx, wf, state)
            events.append({"type": "workflow_time_taken"})
        else:
            state.workflow_status = "unavailable"
            state.workflow_note = (
                f'"{wf.name}" can\'t be completed automatically right now. Apologise briefly '
                "and offer to take a message or connect the caller with a person."
            )

    @staticmethod
    def _finish(
        state: ConversationState, wf: Workflow, outcome: str, events: list[dict[str, object]]
    ) -> None:
        state.workflow_status = "done"
        state.workflow_note = (
            f'IMPORTANT: "{wf.name}" is now DONE; the caller already confirmed. {outcome} Do '
            "not read the details back or ask for confirmation again. In one short sentence, "
            f"tell the caller it's done. {wf.done_message} Then ask if there's anything else."
        ).strip()
        events.append({"type": "workflow_done", "workflow": wf.key})


__all__ = ["WorkflowRunner", "check_answer", "matches", "render"]
