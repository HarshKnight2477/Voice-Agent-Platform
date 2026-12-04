"""Noise that speech-to-text turns into words is ignored; real short answers are kept."""

from __future__ import annotations

import pytest

from voice_platform.voice.transcript_filter import is_noise


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "...",
        "♪",
        "[MUSIC]",
        "(coughs)",
        "[BLANK_AUDIO]",
        "*noise*",
        "you",
        "You.",
        "Thank you for watching!",
        "Thanks for watching.",
        "Please subscribe.",
        "Subtitles by the Amara.org community",
        "Okay. Okay. Okay. Okay. Okay. Okay.",
    ],
)
def test_noise_is_dropped(text: str) -> None:
    assert is_noise(text)


@pytest.mark.parametrize(
    "text",
    [
        "Yes.",
        "No",
        "Okay",
        "Two",
        "Thank you.",  # a caller saying thanks is real
        "Bye.",
        "8 pm",
        "My number is 98111 22233",
        "I want a table for four on Sunday",
        "you can book it under Raj",
        "Yes yes yes",
    ],
)
def test_real_answers_are_kept(text: str) -> None:
    assert not is_noise(text)
