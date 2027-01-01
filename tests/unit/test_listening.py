"""Rules for pauses, "uh-huh", echoes and voices in the background (voice testing, 8.5)."""

from __future__ import annotations

import numpy as np
import pytest
from livekit import rtc
from livekit.agents import llm

from voice_platform.voice.background import BackgroundGate
from voice_platform.voice.listening import (
    TurnEnd,
    answers_early,
    is_echo,
    means_go_on,
    unfinished,
)
from voice_platform.voice.speech_stack import sentences


@pytest.mark.parametrize(
    ("said", "asked", "more"),
    [
        ("Can I leave a message? My number is.", "", True),
        ("I'd like a table for", "", True),
        ("My number is nine eight seven six", "", True),
        ("9876 543", "What's your phone number?", True),
        ("My number is 987-654-3210", "", False),
        ("nine eight seven six five four three to one zero", "What's your phone number?", False),
        ("A table for 4", "", False),
        ("Four", "How many people?", False),
        ("What time do you open on Sunday?", "", False),
        ("", "", False),
    ],
)
def test_waits_when_there_is_more_to_come(said: str, asked: str, more: bool) -> None:
    assert unfinished(said, asked) is more


@pytest.mark.parametrize(
    ("said", "go_on"),
    [
        ("Uh-huh.", True),
        ("Okay.", True),
        ("Yeah, okay, got it.", True),
        ("Sunday?", True),  # fewer words than the agent's setting
        ("Wait!", False),
        ("No.", False),
        ("Okay, but do you have parking?", False),
        ("Do you have parking?", False),
    ],
)
def test_what_stops_the_agent(said: str, go_on: bool) -> None:
    assert means_go_on(said, min_words=2) is go_on
    assert means_go_on(said, min_words=0) is False  # set to stop for anything


def test_a_short_yes_to_the_closing_question_counts() -> None:
    reply = "We're open until 8 PM today. Would you like to book a table?"
    assert not answers_early(reply, speaking_for=0.5)
    assert answers_early(reply, speaking_for=3)
    assert not answers_early("We're open until 8 PM today.", speaking_for=3)


def test_echo_of_the_agents_own_words() -> None:
    reply = "We're open from 10 AM to 2 PM on Sunday. There is free parking behind the building."
    assert is_echo("free parking behind", reply)
    assert is_echo("We're open from 10 o'clock to 2 on Sunday there is free parking", reply)
    assert not is_echo("Is there anything for kids on Sunday?", reply)
    assert is_echo("There is parking behind", reply)  # a word got lost on the way
    assert is_echo("Thanks for calling Sun.", "Hi, thanks for calling Sunrise Cafe.")
    assert not is_echo("How can I pay?", "Thanks for calling. How can I help?")
    times = "I have 3 pm or 4:30 pm free on Thursday. Which suits you?"
    assert not is_echo("3 pm on Thursday", times)  # chosen while the agent was still talking
    # Once the agent is quiet, repeating a few words is how people check what they heard.
    assert not is_echo("10 AM to 2 PM", reply, overlapping=False)


async def test_turn_end_reads_the_whole_turn_and_the_question_before_it() -> None:
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="assistant", content="What's your phone number?")
    ctx.add_message(role="user", content="nine eight seven")
    assert await TurnEnd().predict_end_of_turn(ctx) == 0.0
    ctx.add_message(role="user", content="six five four three two one zero")
    assert await TurnEnd().predict_end_of_turn(ctx) == 1.0
    assert not await TurnEnd().supports_language("hi")


RATE = 24000
FRAME = RATE // 50


def _play(gate: BackgroundGate, level: float, seconds: float) -> float:
    """Feed noise at this level; returns the level that came out at the end."""
    rng = np.random.default_rng(0)
    out = np.zeros(FRAME)
    for _ in range(int(seconds * 50)):
        samples = (rng.standard_normal(FRAME) * level).astype(np.int16)
        frame = gate._process(rtc.AudioFrame(samples.tobytes(), RATE, 1, FRAME))
        out = np.frombuffer(frame.data, dtype=np.int16).astype(float)
    return float(np.sqrt(np.mean(out**2)))


def test_background_is_turned_down_and_the_caller_is_not() -> None:
    gate = BackgroundGate()
    assert _play(gate, 500, 4) > 450  # not switched on: nothing changes
    assert gate.only_background()
    gate.active = True
    assert _play(gate, 500, 1) < 50
    assert _play(gate, 4000, 1) > 3600
    assert not gate.only_background()
    assert _play(gate, 500, 1) < 50


def _talk(gate: BackgroundGate, seconds: float) -> list[bool]:
    """Someone who talks without a break: strong and weak syllables, hardly a pause."""
    found = []
    for i in range(int(seconds * 5)):
        _play(gate, (1500, 3000, 2200, 900, 2600, 1300)[i % 6], 0.2)
        found.append(gate.only_background())
    return found


@pytest.mark.parametrize("line_noise", [10, 300])
def test_a_caller_who_talks_without_a_break_is_not_background(line_noise: float) -> None:
    gate = BackgroundGate()
    _play(gate, line_noise, 3)
    _talk(gate, 2)  # the worker asks only after this much speech
    assert not any(_talk(gate, 5))


def test_a_quiet_line_is_never_touched() -> None:
    gate = BackgroundGate()
    _play(gate, 10, 4)
    assert not gate.only_background()
    gate.active = True
    assert _play(gate, 10, 1) > 8


async def test_opening_hours_are_spoken_day_by_day() -> None:
    """One long "sentence" would keep the caller waiting until all of it is synthesised."""
    stream = sentences().stream()
    stream.push_text("Hours: Monday: 8 am to 8 pm. Tuesday: 8 am to 8 pm. Ask Dr. Rao at 4.30 pm.")
    stream.end_input()
    assert [part.token.strip() async for part in stream] == [
        "Hours: Monday: 8 am to 8 pm.",
        "Tuesday: 8 am to 8 pm.",
        "Ask Dr. Rao at 4.30 pm.",
    ]
