"""A call's outcome and turn timings are worked out in code."""

from __future__ import annotations

from datetime import UTC, datetime

from voice_platform.runtime.outcome import call_outcome
from voice_platform.runtime.state import ActionRecord, ConversationState, EscalationStatus
from voice_platform.voice.livekit_worker import turn_timing


def test_outcomes() -> None:
    assert call_outcome(ConversationState()) == "no_conversation"
    assert call_outcome(ConversationState(turns=3)) == "answered"
    assert call_outcome(ConversationState(turns=3, workflow_status="done")) == "task_completed"
    took = ConversationState(
        turns=4, actions=[ActionRecord(tool="take_message", status="ok", at=datetime.now(UTC))]
    )
    assert call_outcome(took) == "message_taken"
    assert call_outcome(ConversationState(turns=2), transferred=True) == "transferred"
    escalated = ConversationState(turns=2, escalation=EscalationStatus.IN_PROGRESS)
    assert call_outcome(escalated) == "transferred"


def test_turn_timing_in_milliseconds() -> None:
    assert turn_timing("user", {"transcription_delay": 0.42, "end_of_turn_delay": 1.9}) == {
        "stt_ms": 420,
        "end_of_turn_ms": 1900,
        "speaker": "caller",
    }
    agent = turn_timing("assistant", {"llm_node_ttft": 0.81, "e2e_latency": 1.5, "x": 3.0})
    assert agent == {"llm_first_token_ms": 810, "response_ms": 1500, "speaker": "agent"}
    assert turn_timing("assistant", {}) == {}
