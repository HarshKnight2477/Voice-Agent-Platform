"""What a call achieved, decided in code from the call state (never by the model).

One word per call, so the dashboard can count and filter calls by result:
  task_completed   a workflow finished (a booking made, a callback request taken, ...)
  message_taken    the agent took a message for the business
  transferred      the caller was handed to a person
  answered         the caller talked with the agent but no task was completed
  no_conversation  the caller never said anything the agent could use
"""

from __future__ import annotations

from typing import Literal

from voice_platform.runtime.state import ConversationState, EscalationStatus

CallOutcome = Literal[
    "task_completed", "message_taken", "transferred", "answered", "no_conversation"
]
OUTCOMES: tuple[CallOutcome, ...] = (
    "task_completed",
    "message_taken",
    "transferred",
    "answered",
    "no_conversation",
)


# A booking made or changed counts, even if the caller then began something else.
_TASKS = frozenset(
    {
        "book_appointment",
        "reschedule_appointment",
        "cancel_appointment",
        "create_reservation",
        "cancel_reservation",
    }
)


def call_outcome(state: ConversationState, *, transferred: bool = False) -> CallOutcome:
    if transferred or state.escalation in (EscalationStatus.IN_PROGRESS, EscalationStatus.DONE):
        return "transferred"
    if state.workflow_status == "done" or any(
        a.tool in _TASKS and a.status == "ok" for a in state.actions
    ):
        return "task_completed"
    if any(a.tool == "take_message" and a.status == "ok" for a in state.actions):
        return "message_taken"
    if state.turns > 0:
        return "answered"
    return "no_conversation"


__all__ = ["OUTCOMES", "CallOutcome", "call_outcome"]
