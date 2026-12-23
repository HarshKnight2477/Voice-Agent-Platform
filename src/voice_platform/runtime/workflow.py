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
from collections.abc import Callable, Sequence
from datetime import date, time, timedelta
from typing import Any

from voice_platform.agents.config_schema import Workflow, WorkflowStep
from voice_platform.integrations.diary import ANYONE, StaffMember, choose, named, suited
from voice_platform.integrations.ports import (
    BookingConfirmation,
    BookingKind,
    IntegrationError,
    Slot,
    SlotQuery,
)
from voice_platform.runtime.confirmation import is_affirmative
from voice_platform.runtime.llm import ToolCall
from voice_platform.runtime.state import ConversationState
from voice_platform.runtime.when import parse_date, parse_time, spoken_time
from voice_platform.tools.base import ToolContext
from voice_platform.tools.gateway import CallToolCounters, Outcome, ToolGateway
from voice_platform.tools.scheduling import booking_in_words, say_reference, say_slot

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
    change = bool(set(re.findall(r"[a-z]+", goal)) & _CHANGE_WORDS)
    for t in (t.lower() for t in workflow.triggers):
        # "appointment" is not "change my appointment", nor the other way round.
        if (t in goal or goal in t) and bool(set(t.split()) & _CHANGE_WORDS) == change:
            return True
    return False


_CHANGE_WORDS = frozenset({"cancel", "change", "reschedule", "move", "modify", "postpone"})


# "How much is an appointment?" is a question about the business, not a wish to book.
_ASKING = re.compile(
    r"\b(how much|fees?|costs?|prices?|charges?|insurance|where are|address|parking|"
    r"what (should|do) i bring|how long)\b",
    re.IGNORECASE,
)
_WANTING = re.compile(
    r"\b(book|make|schedule|arrange|cancel|move|change|reschedule|(i|we)('d| would) like|"
    r"(i|we) (want|need))\b",
    re.IGNORECASE,
)
_NEVER_MIND = re.compile(
    r"\b(never ?mind|forget (it|about it)|leave it|don'?t want to book|"
    r"(don'?t|do not) (book|need) (it|that|anything)|changed my mind|no longer (want|need)|"
    r"(don'?t|do not) cancel|keep (it|the appointment|my appointment))\b",
    re.IGNORECASE,
)
_ONE_MORE = re.compile(r"\b(another|also|as well|one more|second|too)\b", re.IGNORECASE)
# "The next free time you have": the caller leaves the day to us.
_ANY_DAY = re.compile(
    r"\b((as )?soon as possible|asap|soonest|earliest|first available|next available|next free|"
    r"any ?day|whenever|right away|urgent(ly)?|"
    r"when\b.{0,40}\b(available|free|come in|see (me|him|her|us)))\b",
    re.IGNORECASE,
)
_ANY_TIME = re.compile(r"\b(any ?time|whenever|first (one|available|slot)|earliest)\b", re.I)
_PERIODS: dict[str, tuple[int, int]] = {
    "morning": (0, 12), "afternoon": (12, 17), "evening": (17, 24)
}  # fmt: skip
# How long they've been ill is not when they want to come: "a fever of 102 since Monday".
_PAST = re.compile(
    r"\b(since|last|from the past|for the (last|past))\s+(\w+\s+)?\w+|\byesterday\b|"
    r"\b(fever|temperature)( of| is)? \d+(\.\d+)?|\b\d+(\.\d+)? degrees\b|"
    r"\bgood (morning|afternoon|evening)\b",
    re.IGNORECASE,
)
_MOVE_TO = re.compile(
    r"\bto\s+((?:the |next |this |a )?(?:mon|tues?|wednes|thurs?|fri|satur|sun)day\b.*|"
    r"(?:tomorrow|today|the day after|\d).*)",
    re.IGNORECASE,
)
_BOOKS = ("create_reservation", "book_appointment")
_CHANGES = ("cancel_appointment", "cancel_reservation", "reschedule_appointment")


def mentioned(workflow: Workflow, caller_text: str) -> bool:
    """The caller's own words name the task ("can someone call me back?"). Checked in code
    so a flow starts even if the model forgets to record the caller's goal. A request to
    cancel or change something never starts a flow that creates something."""
    if _ASKING.search(caller_text) and not _WANTING.search(caller_text):
        return False
    said = " " + " ".join(re.findall(r"[a-z0-9']+", caller_text.lower())) + " "
    said = said.replace(" dr ", " doctor ")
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
    r"it's|its|it is|call me|the patient'?s name is|(her|his|the) name is|for)?\s*"
    r"((it's |its |it is )?(for )?(my|our) (son|daughter|wife|husband|mother|father|mom|dad|"
    r"child|baby|brother|sister|friend|grandmother|grandfather)('s name is|,| is)?\s+)?",
    re.IGNORECASE,
)


_NOT_A_NAME = frozenset(
    "yes yeah yep no nope ok okay please thanks thank you hello hi hey the a first second one "
    "sure right correct that that's what sorry pardon uh um hmm wait bye goodbye".split()
)
_SOUNDS_LIKE = {"for": "4", "to": "2", "too": "2", "ate": "8", "won": "1", "o": "0"}
_BETWEEN_DIGITS = re.compile(r"(?<=\d)[\s,.-]+(for|too|to|ate|won|o)[\s,.-]+(?=\d)")
_GOODBYE = re.compile(
    r"^\W*((no|nope|okay|ok|great|bye|goodbye|bye bye|(that'?s|that is|that'?ll be) (all|it)|"
    r"nothing else|(many )?thanks|thank you( (so|very) much)?|have a (good|nice|great) day)\W*)+$",
    re.IGNORECASE,
)
_INDIA = ("Asia/Kolkata", "Asia/Calcutta")


def whole_number(phone: str, timezone: str) -> bool:
    """Whether a phone number has all its digits. Speech-to-text drops or doubles some, and a
    business in India can tell: numbers there have ten, after any 0 or 91."""
    digits = re.sub(r"\D", "", phone)
    if timezone not in _INDIA or (phone.startswith("+") and not digits.startswith("91")):
        return len(digits) >= 7
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    return len(digits.removeprefix("0")) == 10


def extract(step: WorkflowStep, caller_text: str) -> str | None:
    """Pull the answer to the step's question out of what the caller just said."""
    text = caller_text.strip().strip(".!?")
    if step.kind == "phone":
        # Between digits these are digits: "98201 for 5637" is how "...one four five..." comes out.
        spoken = _BETWEEN_DIGITS.sub(lambda m: f" {_SOUNDS_LIKE[m[1]]} ", text.lower())
        words = re.findall(r"[a-z]+|\+|\d+", spoken)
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
        if all(w.lower().strip(",") in _NOT_A_NAME for w in words):
            return None  # "Yes please" to a question it wasn't
        if 1 <= len(words) <= 4 and all(
            w.replace("-", "").replace("'", "").isalpha() for w in words
        ):
            return " ".join(w.capitalize() for w in words)
        return None
    if step.kind == "date":
        return text if len(text.split()) <= 8 else None
    return text or None


def check_answer(
    step: WorkflowStep,
    value: str,
    today: date | None = None,
    staff: Sequence[StaffMember] = (),
) -> str | None:
    """Normalised value, or None if it doesn't look like the kind of answer asked for.
    Dates become YYYY-MM-DD and times HH:MM, so actions get exact values."""
    v = value.strip()
    if not v:
        return None
    if step.kind == "staff":
        return v if v == ANYONE or any(m.name == v for m in staff) else choose(v, staff)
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


_ASK_FOR = {"date": "day", "time": "time"}


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]


def _other_half(at: time) -> time:
    return time((at.hour + 12) % 24, at.minute)


def _is_question(text: str) -> bool:
    return "?" in text or bool(
        re.match(r"\W*(who|which|what|where|how|do you|does|is there|are there)\b", text, re.I)
    )


# A request put as a question: "can I book...?", "is Dr. Rao free tomorrow?".
_REQUEST = re.compile(
    r"^\W*((hi|hello|hey|yes|yeah|okay|ok|so|good \w+)\W+)*"
    r"((can|could|may) (i|we|you|someone|somebody)|is (dr|doctor)|i|we|please)\b",
    re.IGNORECASE,
)
_INFO = re.compile(r"\b(who|which|what|where|how|why|when|do you|does|should)\b", re.IGNORECASE)
_MAX_PLAIN_WORDS = 16
# "My name is Raj Kumar", said before it was asked for.
_INTRODUCES = re.compile(r"\b(my name is|my name's|name is|i'm|i am|this is|it's)\s+", re.I)
_MY_NAME = re.compile(
    r"\b(?:my name is|my name's)\s+([a-z][a-z'-]+(?:\s+(?!and\b|on\b|from\b|my\b)[a-z][a-z'-]+)?)",
    re.IGNORECASE,
)
_ACKS = ("Thank you.", "Got it.", "Perfect.")


def _plain(text: str) -> bool:
    """Only an answer or a request, with nothing else in it to respond to: the flow's next
    question can follow at once, as written. Anything more is left to the model."""
    if len(text.split()) > _MAX_PLAIN_WORDS or _ASKING.search(text):
        return False
    if "?" in text:
        return bool(_REQUEST.match(text)) and not _INFO.search(text)
    return not _is_question(text)


_THINKING = re.compile(
    r"\b(let me (think|see|check)|hold on|one (moment|second|minute)|just a|wait|hang on)\b", re.I
)
_FILLER = frozenset(
    "uh um er hmm the a an so well ok okay yes yeah no please i it is and to of that this".split()
)


def _says_something(text: str) -> bool:
    words = re.findall(r"[a-z']+", text.lower())
    return len(words) > 1 and any(w not in _FILLER for w in words)


def _just_cancel(text: str) -> bool:
    """ "No, cancel that" to a read-back: drop it. Not "cancel my appointment"."""
    said = set(re.findall(r"[a-z]+", text.lower()))
    return "cancel" in said and not said & {"appointment", "booking", "visit", "reservation"}


def _new_time(wf: Workflow, text: str) -> str:
    """ "Move my appointment from Monday to Friday" is about Friday."""
    if wf.action is None or wf.action.tool not in _CHANGES:
        return text
    m = _MOVE_TO.search(text)
    return m[1] if m and wf.action.tool == "reschedule_appointment" else ""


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
        staff: Sequence[StaffMember] = (),
        english: bool = True,
        timezone: str = "UTC",
    ) -> None:
        self._workflows = {w.key: w for w in workflows}
        self._english = english  # the sentences code adds are English
        self._plain = False  # this turn has nothing in it that needs the model
        self._introduced = self._thinking = False
        self._acks = 0
        self._timezone = timezone
        self._short_numbers = 0  # phone numbers that came through with digits missing
        self._lead = ""  # said before the next question ("11 am on Thursday is free.")
        self._gateway = gateway
        self._counters = counters
        # The answer taken from the caller's own words this turn. It wins over whatever the
        # model records for the same detail in this turn (models mangle spoken numbers).
        self._captured: dict[str, str] = {}
        self._today = today
        self._open_at = open_at
        self._say_now: str | None = None
        self._staff = staff
        self._checked: set[str] = set()
        # What the caller was just offered, so "yes", "the second one" or "ten" picks it.
        self._offers: list[Slot] = []
        self._choices: list[BookingConfirmation] = []
        self._asked_for: Workflow | None = None  # the flow the caller's own words call for
        self._found: BookingConfirmation | None = None  # the booking to cancel or move
        self._misses = 0
        self._from: date | None = None  # "as soon as possible": the first free time from here
        self._period: str | None = None  # "in the morning"
        self._fresh = False  # the caller told us something new this turn
        self._by_offer = False  # ...by choosing a time just offered
        self._by_problem: StaffMember | None = None  # chosen from what's wrong, not by name
        self._reference = ""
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
        if self._reference:
            closing += f" Your reference is {say_reference(self._reference)}."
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
        self._fresh = False
        self._by_offer = False
        self._by_problem = None
        self._lead = ""
        self._plain = self._english and _plain(caller_text)
        self._thinking = _THINKING.search(caller_text) is not None
        self._introduced = _INTRODUCES.search(caller_text) is not None
        text = _PAST.sub(" ", caller_text)
        self._note_when(text)
        wf = self.active(state)
        finished = wf is not None and state.workflow_status in ("done", "unavailable")
        if self._english and _GOODBYE.match(caller_text) and state.pending_confirmation is None:
            leaving = re.search(r"\b(bye|goodbye|that|nothing else)\b", caller_text, re.I)
            if (wf is None and leaving) or (finished and (leaving or "no" in caller_text.lower())):
                self._say_now = "You're welcome. Thanks for calling, and goodbye!"
                return
        other = next((w for w in self._workflows.values() if self._wanted(w, caller_text)), None)
        drops = state.workflow_status == "confirming" and _just_cancel(caller_text)
        if drops and wf is not None and wf.action and wf.action.tool.startswith("cancel_"):
            drops = False  # "yes, cancel it" is the go-ahead here
            state.last_user_affirmed = not re.search(r"\b(no|not|don'?t)\b", caller_text, re.I)
        elif drops and state.last_user_affirmed:
            drops = False
        if wf is not None and not drops and self._switches(wf, other, state, caller_text):
            self._reset(state, keep_name=other is not wf)
            wf = None
        if wf is None:
            if other is not None and not state.intent:
                state.intent = other.triggers[0]
            if other is not None:  # "a table for Thursday at 8 pm": keep what they already said
                self._fresh = True
                self._asked_for = other
                self._take_volunteered(other, state, _new_time(other, text), skip=None)
            return
        if state.workflow_status in ("collecting", "confirming") and (
            drops or _NEVER_MIND.search(caller_text)
        ):
            self._reset(state, keep_name=True)
            state.workflow_note = "The caller changed their mind. Nothing was booked or changed."
            self._say_now = (
                "No problem, I've left everything as it is. Is there anything else I can help with?"
            )
            return
        if state.workflow_status == "confirming":  # "actually make it four people"
            self._take_volunteered(wf, state, text, skip=None, replace=True)
            return
        if state.workflow_status != "collecting":
            return
        if self._choices:
            self._found = self._pick_booking(text)
            self._fresh = self._found is not None
            return
        if self._offers and self._take_offer(state, text):
            return
        self._new_wish(wf, state, text)
        step = next((s for s in wf.steps if s.slot == state.workflow_awaiting), None)
        if step is not None and not state.slots.get(step.slot):
            clean = self._answer(step, text)
            if clean is not None:
                self._keep(state, step.slot, clean)
        self._take_volunteered(wf, state, text, skip=step.slot if step else None)

    def _new_wish(self, wf: Workflow, state: ConversationState, text: str) -> None:
        """ "What about the 25th?" or "when is she free, then?" while choosing a time."""
        kinds = {s.slot: s.kind for s in wf.steps}
        date_slot = next((k for k, kind in kinds.items() if kind == "date"), "")
        time_slot = next((k for k, kind in kinds.items() if kind == "time"), "")
        if not state.slots.get(date_slot) or kinds.get(state.workflow_awaiting or "") != "time":
            return
        day = parse_date(text, self._today())
        if day is not None and day.isoformat() != state.slots[date_slot]:
            self._drop(state, time_slot)
            self._keep(state, date_slot, day.isoformat())
        elif self._from is not None and _ANY_DAY.search(text):
            self._drop(state, date_slot, time_slot)

    def _answer(self, step: WorkflowStep, text: str) -> str | None:
        if step.kind == "staff":
            who = choose(text, self._staff)
            if who is None and _says_something(text) and not _is_question(text):
                # They told us the problem, and it's nobody's speciality in particular.
                first = next((m for m in self._staff if m.first_choice), None)
                who = first.name if first else ANYONE
            person = next((m for m in self._staff if m.name == who), None)
            if person is not None and named(text, self._staff) is None:
                self._by_problem = person
            return who
        if step.kind == "name" and self._thinking:
            return None
        value = extract(step, text)
        clean = check_answer(step, value, self._today()) if value is not None else None
        if clean is not None and step.kind == "time":
            clean = self._within_hours(clean, text)
        if clean is not None and step.kind == "phone" and not self._whole(clean):
            return None
        return clean

    def _whole(self, phone: str) -> bool:
        """Asks again, twice at most, for a number with too few or too many digits."""
        if whole_number(phone, self._timezone) or self._short_numbers >= 2:
            return True
        self._short_numbers += 1
        if self._english:
            self._say_now = (
                "Sorry, I didn't get all of that number. Could you say it again, one digit at a "
                "time?"
                if self._short_numbers == 1
                else "I'm still missing part of it. Once more, slowly, please: all ten digits?"
            )
        return False

    def _keep(self, state: ConversationState, slot: str, value: str) -> None:
        self._captured[slot] = value
        self._heard[slot] = value
        self._fresh = True
        state.slots = {**state.slots, slot: value}

    def _drop(self, state: ConversationState, *slots: str) -> None:
        state.slots = {k: v for k, v in state.slots.items() if k not in slots}
        for slot in slots:
            self._heard.pop(slot, None)
            self._captured.pop(slot, None)

    def _note_when(self, text: str) -> None:
        """Loose wishes about the day or time, kept until a time is chosen."""
        said = text.lower()
        if parse_date(said, self._today()) is not None:
            self._from = None
        elif "next week" in said:
            self._from = self._today() + timedelta(days=7 - self._today().weekday())
        elif _ANY_DAY.search(said):
            self._from, self._period = self._today(), None
        found = next((p for p in _PERIODS if re.search(rf"\b{p}\b", said)), None)
        self._period = found or (None if _ANY_TIME.search(said) else self._period)

    def _wanted(self, wf: Workflow, caller_text: str) -> bool:
        if mentioned(wf, caller_text):
            return True
        if (
            wf.action is not None
            and wf.action.tool == "book_appointment"
            and not set(re.findall(r"[a-z]+", caller_text.lower())) & _CHANGE_WORDS
            and not _ASKING.search(caller_text)
            and named(caller_text, self._staff) is not None
            and (
                re.search(r"\b(want|need|like to|available|free|see)\b", caller_text, re.I)
                or parse_date(caller_text, self._today()) is not None
            )
        ):
            return True  # "I need Doctor Rao tomorrow at ten"
        # "I've had a fever for two days" to a clinic: they want to see somebody.
        return bool(
            wf.action is not None
            and wf.action.tool in _BOOKS
            and any(s.kind == "staff" for s in wf.steps)
            and not _is_question(caller_text)
            and not _ASKING.search(caller_text)
            and not set(re.findall(r"[a-z]+", caller_text.lower())) & _CHANGE_WORDS
            and suited(caller_text, self._staff) is not None
        )

    @staticmethod
    def _switches(
        wf: Workflow, other: Workflow | None, state: ConversationState, caller_text: str
    ) -> bool:
        """Whether the caller has moved on from the running (or finished) flow to another."""
        if other is None:
            return False
        if state.workflow_status in ("done", "unavailable"):
            return other is not wf or bool(
                _ONE_MORE.search(caller_text) or _WANTING.search(caller_text)
            )
        change = other.action is not None and other.action.tool in _CHANGES
        return other is not wf and change and bool(_WANTING.search(caller_text))

    def _reset(self, state: ConversationState, *, keep_name: bool) -> None:
        wf = self.active(state)
        steps = wf.steps if wf else []
        gone = {s.slot for s in steps if s.kind != "phone" and not (keep_name and s.kind == "name")}
        self._drop(state, *gone)
        state.required_slots = [r for r in state.required_slots if r not in {s.slot for s in steps}]
        state.workflow_key = state.workflow_awaiting = state.intent = None
        state.workflow_status = ""
        state.workflow_note = ""
        state.pending_confirmation = None
        self._offers, self._choices, self._found = [], [], None
        self._misses, self._reference, self._from, self._period = 0, "", None, None
        self._checked = set()

    def _take_offer(self, state: ConversationState, text: str) -> bool:
        """The caller's answer to "10 am or 11:30 am?". True if it settled the matter."""
        offers = self._offers
        said = text.lower()
        day = parse_date(said, self._today())
        at = parse_time(said, strict=True)
        if at is None and len(said.split()) <= 6 and not re.search(r"\b(one|second)\b", said):
            at = parse_time(said)
        fits = [
            s
            for s in offers
            if (day is None or s.starts_at.date() == day)
            and (at is None or s.starts_at.time() in (at, _other_half(at)))
        ]
        if day is None and at is None:
            fits = []
            if re.search(r"\b(first|earlier|former|sooner|any|either|earliest)\b", said):
                fits = offers[:1]
            elif re.search(r"\b(second|later|latter|last|other one)\b", said):
                fits = offers[-1:]
            elif is_affirmative(text):
                if len(offers) > 1:
                    self._say_now = f"Which one, {' or '.join(self._short(offers))}?"
                    return True
                fits = offers
            else:
                people = choose(text, self._staff)
                fits = [s for s in offers if s.staff and s.staff == people]
        if len(fits) != 1:
            self._offers = []
            return False
        self._offers = []
        self._by_offer = True
        self._keep(state, "date", fits[0].starts_at.date().isoformat())
        self._keep(state, "time", fits[0].starts_at.strftime("%H:%M"))
        return True

    @staticmethod
    def _short(offers: list[Slot]) -> list[str]:
        one_day = len({s.starts_at.date() for s in offers}) == 1
        return [
            spoken_time(s.starts_at.time())
            if one_day
            else f"{s.starts_at:%A} at {spoken_time(s.starts_at.time())}"
            for s in offers
        ]

    def _pick_booking(self, text: str) -> BookingConfirmation | None:
        day = parse_date(text, self._today())
        who = choose(text, self._staff)
        said = text.lower()
        fits = [
            c
            for c in self._choices
            if (day is not None and c.starts_at.date() == day) or (who and c.staff == who)
        ]
        if not fits and re.search(r"\b(first|earlier|former)\b", said):
            fits = self._choices[:1]
        elif not fits and re.search(r"\b(second|later|latter|last|other)\b", said):
            fits = self._choices[-1:]
        return fits[0] if len(fits) == 1 else None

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
            elif step.kind == "phone":
                digits = extract(step, caller_text) or ""
                if len(digits.lstrip("+")) >= 10 and whole_number(digits, self._timezone):
                    clean = check_answer(step, digits)
            elif step.kind == "name":
                m = _MY_NAME.search(caller_text)
                clean = " ".join(w.capitalize() for w in m[1].split()) if m else None
            elif step.kind == "staff":
                person = named(caller_text, self._staff)
                if person is None and not replace:
                    person = self._by_problem = suited(caller_text, self._staff)
                clean = person.name if person else None
            if clean is not None and clean != state.slots.get(step.slot):
                self._keep(state, step.slot, clean)

    def question_due(self, state: ConversationState) -> str | None:
        """The question the flow is waiting on, as written in its setup."""
        wf = self.active(state)
        if wf is None or state.workflow_status != "collecting":
            return None
        step = next((s for s in wf.steps if s.slot == state.workflow_awaiting), None)
        return step.question if step else None

    def fixed_reply(self, state: ConversationState, events: list[dict[str, object]]) -> str | None:
        """What to say when code has already worded it: no need to wait for the model."""
        return self._say_now or self.readback_due(state) or self.done_due(state, events)

    def say_due(self) -> str | None:
        """A sentence the flow worded itself this turn (a taken time and the free ones)."""
        return self._say_now

    # ------------------------------------------------------------ the diary

    def _query(
        self, wf: Workflow, state: ConversationState, day: date, at: time | None
    ) -> SlotQuery:
        size = str(state.slots.get("party_size", "1"))
        action = wf.action.tool if wf.action else ""
        kind: BookingKind = "appointment" if "appointment" in action else "reservation"
        who = next((str(state.slots.get(s.slot, "")) for s in wf.steps if s.kind == "staff"), "")
        if self._found is not None:
            who = self._found.staff  # a visit stays with the same person when it moves
        return SlotQuery(
            kind=kind,
            day=day,
            preferred_time=at,
            party_size=int(size) if size.isdigit() else 1,
            staff=who,
        )

    async def _use_diary(self, ctx: ToolContext, wf: Workflow, state: ConversationState) -> bool:
        """Look at the diary in code as soon as there is something to look up, so the agent
        never has to promise to "check", never guesses a free time, and says why when there
        isn't one. True if it worded this turn's reply."""
        diary = ctx.services.get("scheduling")
        tool = wf.action.tool if wf.action else ""
        if diary is None or (tool and tool not in (*_BOOKS, "reschedule_appointment")):
            return False
        if tool in _CHANGES and self._found is None:
            return False  # which booking comes first
        day = parse_date(str(state.slots.get("date", "")), self._today())
        if any(s.kind == "staff" and not state.slots.get(s.slot) for s in self._steps(wf)):
            # Who it's with comes first, but a day nobody works is said right away.
            if day is not None and self._fresh and day >= self._today():
                why = diary.diary.closed_that_day(self._query(wf, state, day, None))
                if why:
                    self._drop(state, "date", "time")
                    self._from = day
                    self._lead = f"Sorry, {why}."
            return False
        at = parse_time(str(state.slots.get("time", "")))
        try:
            if day is None:
                if self._from is None or not any(s.slot == "date" for s in wf.steps):
                    return False
                start, self._from = self._from, None
                query = self._query(wf, state, start, at or self._middle())
                return self._offer(ctx, state, "", await diary.next_free(query), query)
            query = self._query(wf, state, day, at)
            try:
                diary.diary.check_window(day)
            except IntegrationError as exc:
                self._drop(state, "date")
                self._ask_again(state, "date", f"Sorry, {_lower(exc.message)}")
                return True
            if at is None:
                if query.kind != "appointment" or not self._fresh:
                    return False
                return await self._offer_that_day(ctx, state, query)
            key = f"{day} {at} {query.staff}"
            if key in self._checked:
                return False
            near = await diary.find_slots(query, limit=3)
            if any(s.starts_at.time().replace(tzinfo=None) == at for s in near):
                self._checked.add(key)
                if self._fresh and not self._by_offer:
                    when = say_slot(near[0], ctx.config.business.timezone).split(" at ")[0]
                    self._lead = f"{spoken_time(at)} on {when} is free."
                    self._lead = self._lead[:1].upper() + self._lead[1:]
                return False
            await self._not_free(ctx, state, query, near)
            return True
        except IntegrationError:
            return False  # can't tell; the booking itself checks again

    def _middle(self) -> time | None:
        return {"morning": time(10), "afternoon": time(14), "evening": time(18)}.get(
            self._period or ""
        )

    async def _offer_that_day(
        self, ctx: ToolContext, state: ConversationState, query: SlotQuery
    ) -> bool:
        slots = await ctx.services["scheduling"].find_slots(query, limit=200)
        if not slots:
            await self._not_free(ctx, state, query, [])
            return True
        first, last = _PERIODS.get(self._period or "", (0, 24))
        fit = [s for s in slots if first <= s.starts_at.hour < last]
        lead = ""
        if not fit:
            lead = f"Sorry, there's nothing free in the {self._period}. "
            fit = slots
        self._offers = [fit[0]] if len(fit) == 1 else [fit[0], fit[len(fit) // 2]]
        when = say_slot(fit[0], ctx.config.business.timezone).split(" at ")[0]
        who = query.staff if query.staff and query.staff != ANYONE else ""
        if self._by_problem is not None and self._by_problem.role:
            who = f"{who}, our {_lower(self._by_problem.role)},"
        times = " or ".join(self._short(self._offers))
        has = f"{who} has {times} free" if who else f"I have {times} free"
        ask = "Would that suit you?" if len(self._offers) == 1 else "Which would suit you better?"
        self._say(state, "time", f"{lead}{has} on {when}. {ask}")
        return True

    async def _not_free(
        self, ctx: ToolContext, state: ConversationState, query: SlotQuery, near: list[Slot]
    ) -> None:
        """The time asked for can't be had: say so, say why, and offer what can."""
        at = query.preferred_time
        state.pending_confirmation = None
        if near:
            self._drop(state, "time")
            self._offers = [s for s in near if s.starts_at.time().replace(tzinfo=None) != at][:2]
            gone = f"Sorry, {spoken_time(at)} isn't free" if at else "Sorry, that isn't free"
            if self._offers:
                free = " or ".join(self._short(self._offers))
                self._say(state, "time", f"{gone}. I can do {free}. Which would suit you better?")
            else:
                self._ask_again(state, "time", f"{gone}.")
            return
        self._drop(state, "date", "time")
        calendar = ctx.services["scheduling"]
        why = calendar.diary.why_nothing(query)
        self._offer(ctx, state, f"Sorry, {why}. ", await calendar.next_free(query), query)

    def _offer(
        self,
        ctx: ToolContext,
        state: ConversationState,
        lead: str,
        slots: list[Slot],
        query: SlotQuery,
    ) -> bool:
        """Offer the first free times on other days."""
        if not slots:
            state.workflow_status = "unavailable"
            self._say_now = (
                f"{lead}Nothing is free in the coming weeks, I'm afraid. Would you like to leave "
                "a message so someone can call you back?"
            )
            state.workflow_note = "Nothing can be booked. Offer to take a message."
            return True
        self._offers = slots[:2]
        named_person = bool(query.staff) and query.staff != ANYONE
        tz = ctx.config.business.timezone
        times = " or ".join(say_slot(s, tz, with_staff=not named_person) for s in self._offers)
        who = query.staff if named_person else ""
        if who and self._by_problem is not None and self._by_problem.role:
            who = f"{who}, our {_lower(self._by_problem.role)},"
        one = len(self._offers) == 1
        ask = "Would that suit you?" if one else "Which would suit you better?"
        are = "time is" if one else "times are"
        text = f"{lead}{who + ' can see you' if who else f'The next free {are}'} {times}. {ask}"
        self._say(state, "date", text)
        return True

    def _say(self, state: ConversationState, awaiting: str, words: str) -> None:
        state.workflow_status = "collecting"
        state.workflow_awaiting = awaiting
        self._say_now = words
        state.workflow_note = (
            f'Nothing is booked yet. You just told the caller: "{words}" Wait for their choice.'
        )

    def _ask_again(self, state: ConversationState, awaiting: str, lead: str) -> None:
        self._say(state, awaiting, f"{lead} What other {_ASK_FOR[awaiting]} would suit you?")

    # ------------------------------------------------------------ an existing booking

    async def _find_booking(
        self, ctx: ToolContext, wf: Workflow, state: ConversationState, events: list[Any]
    ) -> bool:
        """For cancelling or moving: find the booking from the name and phone number it was
        made with. True if it worded this turn's reply."""
        calendar = ctx.services.get("scheduling")
        if calendar is None or wf.action is None or wf.action.tool not in _CHANGES:
            return False
        if self._found is not None:
            if self._choices:  # just chosen from several
                self._choices = []
                return self._ask_new_day(ctx, wf, state)
            return False
        if self._choices:
            both = " or ".join(self._booking_words(ctx, c) for c in self._choices)
            self._say(state, state.workflow_awaiting or "", f"Which one do you mean, {both}?")
            return True
        name = next((s.slot for s in wf.steps if s.kind == "name"), "")
        phone = next((s.slot for s in wf.steps if s.kind == "phone"), "")
        if not state.slots.get(name) or not state.slots.get(phone):
            return False
        found = await calendar.find_bookings(state.slots[name], state.slots[phone])
        if not found:
            self._misses += 1
            events.append({"type": "workflow_booking_not_found"})
            if self._misses >= 2:
                state.workflow_status = "unavailable"
                self._say_now = (
                    "I'm sorry, I still can't find it. Shall I take a message so someone can "
                    "look into it and call you back?"
                )
                state.workflow_note = "The booking wasn't found. Offer to take a message."
                return True
            heard = state.slots[name]
            self._drop(state, name, phone)
            self._say(
                state,
                name,
                f"I can't find a booking for {heard} with that phone number. Could you tell me "
                "again the name it's under?",
            )
            return True
        if len(found) > 1:
            self._choices = found[:3]
            both = " or ".join(self._booking_words(ctx, c) for c in self._choices)
            several = "two" if len(found) == 2 else "a few"
            self._say(state, "", f"I can see {several}: {both}. Which one do you mean?")
            return True
        self._found = found[0]
        return self._ask_new_day(ctx, wf, state)

    @staticmethod
    def _booking_words(ctx: ToolContext, c: BookingConfirmation) -> str:
        words = booking_in_words(c, ctx.config.business.timezone)
        return words.removeprefix("the appointment with ") if c.staff else words

    def _ask_new_day(self, ctx: ToolContext, wf: Workflow, state: ConversationState) -> bool:
        if self._found is None or not any(s.slot == "date" for s in wf.steps):
            return False
        if state.slots.get("date") or self._from is not None:
            self._fresh = True
            return False
        words = booking_in_words(self._found, ctx.config.business.timezone)
        self._say(state, "date", f"I've found {words}. What day would you like instead?")
        return True

    def _opening(self, wf: Workflow, asked_before: str | None) -> str:
        """The few words before the flow's next question."""
        if self._lead:
            return self._lead
        if self._by_problem is not None:
            role = f", our {_lower(self._by_problem.role)}," if self._by_problem.role else ""
            return f"{self._by_problem.name}{role} can see you about that."
        if asked_before is None:
            return "Of course."
        words = _ACKS[: 2 if wf.action and wf.action.tool.startswith("cancel_") else None]
        self._acks += 1
        return words[(self._acks - 1) % len(words)]

    def _steps(self, wf: Workflow) -> list[WorkflowStep]:
        """The steps that apply: nobody is asked who they want to see where there's no choice."""
        return [s for s in wf.steps if s.kind != "staff" or self._staff]

    async def _offer_others(self, ctx: ToolContext, wf: Workflow, state: ConversationState) -> None:
        """The booking itself was refused: somebody was quicker, or the time isn't bookable."""
        day = parse_date(str(state.slots.get("date", "")), self._today())
        at = parse_time(str(state.slots.get("time", "")))
        state.workflow_status = "collecting"
        state.pending_confirmation = None
        calendar = ctx.services.get("scheduling")
        if calendar is not None and day is not None:
            query = self._query(wf, state, day, at)
            try:
                near = await calendar.find_slots(query, limit=3)
                await self._not_free(ctx, state, query, near)
                return
            except IntegrationError:
                pass
        self._drop(state, "time")
        gone = f"Sorry, {spoken_time(at)} isn't free." if at else "Sorry, that time isn't free."
        self._ask_again(state, "time", gone)

    async def advance(self, ctx: ToolContext, events: list[dict[str, object]]) -> None:
        state = ctx.state
        wf = self.active(state)
        if wf is None:
            wf = self._asked_for or next(
                (w for w in self._workflows.values() if matches(w, state.intent)), None
            )
            self._asked_for = None
            if wf is None:
                return
            state.workflow_key = wf.key
            state.workflow_status = "collecting"
            state.required_slots = list(
                dict.fromkeys([*state.required_slots, *(s.slot for s in self._steps(wf))])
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
            clean = check_answer(step, raw, self._today(), self._staff)
            if clean is None:
                state.slots = {k: v for k, v in state.slots.items() if k != step.slot}
                events.append({"type": "workflow_invalid_answer", "slot": step.slot})
            elif clean != raw:
                state.slots = {**state.slots, step.slot: clean}

        if self._say_now is not None:
            return
        if state.workflow_status == "collecting":
            if await self._find_booking(ctx, wf, state, events):
                return
            if await self._use_diary(ctx, wf, state):
                events.append({"type": "workflow_offered_times", "offers": len(self._offers)})
                return

        missing = [s for s in self._steps(wf) if not state.slots.get(s.slot)]
        asked_before = state.workflow_awaiting
        state.workflow_awaiting = missing[0].slot if missing else None
        if missing:
            state.workflow_status = "collecting"
            if missing[0].kind == "name" and self._introduced and asked_before is None:
                self._plain = False  # "I'm Asha": the model picks the name out
            invalid = any(
                e.get("type") == "workflow_invalid_answer" and e.get("slot") == missing[0].slot
                for e in events
            )
            retry = invalid or (asked_before == missing[0].slot and not self._captured)
            if self._plain and retry and not self._lead:
                self._lead = "Take your time." if self._thinking else "Sorry, I didn't catch that."
            if self._plain:
                # Nothing to think about: the next question, straight away and as written.
                self._say_now = f"{self._opening(wf, asked_before)} {missing[0].question}".strip()
                state.workflow_note = (
                    f'You are taking the caller through "{wf.name}". Nothing is booked or '
                    f'changed yet. You just said: "{self._say_now}" Wait for their answer.'
                )
                return
            if self._lead:
                self._by_problem = None
            how = (
                "You didn't get a usable answer to it last time, so say briefly what you "
                "missed and ask in different words."
                if retry
                else "If the caller just gave you a detail, start with one short word of "
                "acknowledgement that varies (Great, Lovely, Perfect, Got it), never "
                "'Thanks for ...'."
            )
            if self._by_problem is not None:
                how = (
                    f"First say that {self._by_problem.name}"
                    + (f", our {_lower(self._by_problem.role)}," if self._by_problem.role else "")
                    + " can see them about that. "
                    + how
                )
            if self._lead:
                how = f'First say: "{self._lead}" ' + how
            state.workflow_note = (
                f'You are taking the caller through "{wf.name}". Nothing is booked or changed '
                "yet, so never say that it is. Answer what they just asked, if anything. Next"
                " question, reworded "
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
        if self._found is not None:
            args["reference"] = self._found.reference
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
            booked = result.output
            if wf.action.tool == "book_appointment":
                self._reference = str(getattr(booked, "reference", ""))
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
            await self._offer_others(ctx, wf, state)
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
