"""Spoken dates and times for step-by-step flows."""

from __future__ import annotations

from datetime import date, time

import pytest

from voice_platform.runtime.when import parse_date, parse_time, spoken_time

TODAY = date(2026, 12, 2)  # a Wednesday


@pytest.mark.parametrize(
    "said,expected",
    [
        ("today", TODAY),
        ("tomorrow please", date(2026, 12, 3)),
        ("kal", date(2026, 12, 3)),
        ("day after tomorrow", date(2026, 12, 4)),
        ("this friday", date(2026, 12, 4)),
        ("wednesday", TODAY),
        ("next wednesday", date(2026, 12, 9)),
        ("5th december", date(2026, 12, 5)),
        ("December 25", date(2026, 12, 25)),
        ("5th January", date(2027, 1, 5)),  # already past this year: next year
        ("5/1", date(2027, 1, 5)),  # day first
        ("2026-12-10", date(2026, 12, 10)),
        ("31st february", None),
        ("sometime soon", None),
    ],
)
def test_dates(said: str, expected: date | None) -> None:
    assert parse_date(said, TODAY) == expected


@pytest.mark.parametrize(
    "said,expected",
    [
        ("7:30 pm", time(19, 30)),
        ("7 p.m.", time(19, 0)),
        ("19:30", time(19, 30)),
        ("half past seven", time(19, 30)),
        ("seven thirty", time(19, 30)),
        ("at 6", time(18, 0)),  # an evening booking, not 6 am
        ("9 in the morning", time(9, 0)),
        ("12 am", time(0, 0)),
        ("noon", time(12, 0)),
        ("8 baje", time(8, 0)),
        ("whenever", None),
        ("a table for 4 people", None),
    ],
)
def test_times(said: str, expected: time | None) -> None:
    assert parse_time(said) == expected


@pytest.mark.parametrize(
    "said,expected",
    [
        ("1130 Morning", time(11, 30)),  # speech-to-text drops the colon
        ("930 pm", time(21, 30)),
        ("730", time(19, 30)),  # read like "7:30", an evening table
    ],
)
def test_times_written_without_a_colon(said: str, expected: time) -> None:
    assert parse_time(said) == expected


@pytest.mark.parametrize(
    "said,expected",
    [
        ("Yes, this is 11 AM available.", time(11, 0)),
        ("Thursday at 8 pm please", time(20, 0)),
        ("around seven in the evening", time(19, 0)),
        ("Two", None),  # a short answer to another question is not a time
        ("4 people", None),
        ("I want a reservation for Thursday.", None),
    ],
)
def test_strict_times_only_take_clear_times(said: str, expected: time | None) -> None:
    assert parse_time(said, strict=True) == expected


def test_spoken_time() -> None:
    assert spoken_time(time(20, 0)) == "8 pm"
    assert spoken_time(time(11, 30)) == "11:30 am"
