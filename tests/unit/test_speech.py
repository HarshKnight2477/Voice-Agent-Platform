"""What the agent says is cleaned for a voice before it is spoken."""

from __future__ import annotations

from voice_platform.runtime.speech import to_speech


def test_emoji_are_not_spoken() -> None:
    assert to_speech("Hello! How can I help you today? 😊") == "Hello! How can I help you today?"


def test_a_leaked_instruction_keeps_only_the_quoted_line() -> None:
    said = 'Acknowledge the request and ask about the party size. "Lovely, how many of you?"'
    assert to_speech(said) == "Lovely, how many of you?"


def test_ordinary_lines_are_untouched() -> None:
    assert to_speech('Say "cheese" when you arrive, Raj.') == 'Say "cheese" when you arrive, Raj.'
    assert to_speech("Tell me your name, please.") == "Tell me your name, please."
