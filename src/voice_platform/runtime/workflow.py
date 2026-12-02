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
from datetime import date

from voice_platform.agents.config_schema import Workflow, WorkflowStep
from voice_platform.runtime.llm import ToolCall
from voice_platform.runtime.state import ConversationState
from voice_platform.runtime.when import parse_date, parse_time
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
    ) -> None:
        self._workflows = {w.key: w for w in workflows}
        self._gateway = gateway
        self._counters = counters
        # The answer taken from the caller's own words this turn. It wins over whatever the
        # model records for the same detail in this turn (models mangle spoken numbers).
        self._captured: dict[str, str] = {}
        self._today = today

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
        wf = self.active(state)
        if wf is None:
            wf = next((w for w in self._workflows.values() if mentioned(w, caller_text)), None)
            if wf is not None and not state.intent:
                state.intent = wf.triggers[0]
            return
        if state.workflow_status != "collecting" or not state.workflow_awaiting:
            return
        step = next((s for s in wf.steps if s.slot == state.workflow_awaiting), None)
        if step is None or state.slots.get(step.slot):
            return
        value = extract(step, caller_text)
        clean = check_answer(step, value, self._today()) if value is not None else None
        if clean is not None:
            self._captured = {step.slot: clean}
            state.slots = {**state.slots, step.slot: clean}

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

        missing = [s for s in wf.steps if not state.slots.get(s.slot)]
        state.workflow_awaiting = missing[0].slot if missing else None
        if missing:
            state.workflow_status = "collecting"
            state.workflow_note = (
                f'You are taking the caller through "{wf.name}". Your next reply must '
                f"ask only this (in your own words, one short sentence): {missing[0].question} "
                "Their answers are recorded automatically; don't call any tool for them."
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
            {"type": "workflow_action", "workflow": wf.key, "outcome": result.outcome.value}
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
            # The time isn't free (or isn't bookable): ask for another one, keep the rest.
            state.slots = {k: v for k, v in state.slots.items() if k != "time"}
            state.pending_confirmation = None
            state.workflow_status = "collecting"
            state.workflow_awaiting = "time"
            state.workflow_note = (
                "That time isn't available. Find free times on that day with the "
                "availability tool, offer two of them, and ask which one suits the caller."
            )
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
