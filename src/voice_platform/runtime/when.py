"""Understanding spoken dates and times ("tomorrow", "next Friday", "5th December",
"half past seven", "7 pm") as ISO values in the business's local calendar.

Deterministic on purpose: a booking must never depend on how the model felt like reading
a date. Anything ambiguous or unrecognised returns None, and the caller is asked again.
"""

from __future__ import annotations

import re
from datetime import date, time, timedelta

_WEEKDAYS = {
    name: i
    for i, names in enumerate(
        [
            ("monday", "mon", "somvar"),
            ("tuesday", "tue", "tues", "mangalvar"),
            ("wednesday", "wed", "budhvar"),
            ("thursday", "thu", "thurs", "guruvar"),
            ("friday", "fri", "shukravar"),
            ("saturday", "sat", "shanivar"),
            ("sunday", "sun", "ravivar", "itvar"),
        ]
    )
    for name in names
}
_MONTHS = {
    name: i + 1
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ]
    )
    for name in names
}
_NUM_WORDS = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve".split()
    )
}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+|\d+", text.lower())


def parse_date(text: str, today: date) -> date | None:
    t = text.strip().lower()
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    words = _words(t)
    joined = " ".join(words)
    if "day after tomorrow" in joined or "parson" in words or "parso" in words:
        return today + timedelta(days=2)
    if "tomorrow" in words or "kal" in words:  # "kal" (Hindi) means tomorrow when booking
        return today + timedelta(days=1)
    if "today" in words or "tonight" in words or "aaj" in words:
        return today
    exact = _day_of_month(t, words, today)  # before weekdays: "Wednesday the 30th"
    if exact is not None:
        return exact
    for i, w in enumerate(words):
        if w in _WEEKDAYS:
            ahead = (_WEEKDAYS[w] - today.weekday()) % 7
            if i > 0 and words[i - 1] == "next" and ahead == 0:
                ahead = 7
            return today + timedelta(days=ahead)
    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})\b", t)  # "5/12": day first, as in India
    return _coming(int(m[1]), int(m[2]), today) if m else None


def _day_of_month(t: str, words: list[str], today: date) -> date | None:
    """ "5th December", "the 25th of December", "December 5", or just "the 28th"."""
    for i, w in enumerate(words):
        if w in _MONTHS:
            # "25", "th", "of", "december" / "december", "the", "25", "th"
            for j in (i - 1, i + 1, i - 2, i - 3, i + 2):
                if 0 <= j < len(words) and re.fullmatch(r"\d{1,2}", words[j]):
                    return _coming(int(words[j]), _MONTHS[w], today)
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b(?! (?:one|option|slot))", t)
    if m is None:
        return None
    for ahead in range(62):
        if (today + timedelta(days=ahead)).day == int(m[1]):
            return today + timedelta(days=ahead)
    return None


def _coming(day: int, month: int, today: date) -> date | None:
    try:
        candidate = date(today.year, month, day)
    except ValueError:
        return None
    if candidate < today:  # "5th January" said in December means next year
        try:
            candidate = date(today.year + 1, month, day)
        except ValueError:
            return None
    return candidate


def parse_time(text: str, *, strict: bool = False) -> time | None:
    """A time from what the caller said. `strict`: only when it is clearly a time ("7 pm",
    "7:30", "seven in the evening", "8 o'clock"), for picking a time out of a sentence that
    answered a different question."""
    t = text.strip().lower().replace("a.m.", "am").replace("p.m.", "pm")
    # "1130", "930 pm": speech-to-text often writes a time without the colon.
    t = re.sub(r"\b(1[0-2]|0?[1-9])([0-5]\d)\b(?!\s*(?:people|guests|persons))", r"\1:\2", t)
    if re.search(r"\bnoon\b", t):
        return time(12, 0)
    if re.search(r"\bmidnight\b", t):
        return time(0, 0)
    words = _words(t)
    meridiem = (
        "pm"
        if {"pm", "evening", "night", "tonight", "afternoon"} & set(words)
        else ("am" if "am" in words or "morning" in words else None)
    )
    hour = minute = None
    m = re.search(r"\b([01]?\d|2[0-3])(?:[:.]([0-5]\d))?\s*(am|pm)?\b", t)
    if m and (
        m[2]
        or m[3]
        or meridiem
        or int(m[1]) > 12
        or "baje" in words
        or "o'clock" in t
        or "oclock" in words
        or (not strict and len(words) <= 3)  # a short answer like "at 9" is the time itself
    ):
        hour, minute = int(m[1]), int(m[2] or 0)
    elif not strict or meridiem or "o'clock" in t or "oclock" in words:
        for i, w in enumerate(words):
            if w in _NUM_WORDS and 1 <= _NUM_WORDS[w] <= 12:
                hour, minute = _NUM_WORDS[w], 0
                if i > 0 and words[i - 1] == "past" and i > 1 and words[i - 2] == "half":
                    minute = 30
                elif i > 1 and words[i - 2 : i] == ["quarter", "past"]:
                    minute = 15
                elif i > 1 and words[i - 2 : i] == ["quarter", "to"]:
                    hour, minute = (hour - 1) or 12, 45
                elif i + 1 < len(words) and words[i + 1] == "thirty":
                    minute = 30
                elif i + 1 < len(words) and words[i + 1] == "fifteen":
                    minute = 15
                elif i + 1 < len(words) and words[i + 1] == "fortyfive":
                    minute = 45
                break
    if hour is None or minute is None:
        return None
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    elif meridiem is None and 1 <= hour <= 7:
        hour += 12  # "seven thirty" for a booking means evening, not 7:30 am
    if not 0 <= hour <= 23:
        return None
    return time(hour, minute)


def spoken_time(at: time) -> str:
    """How a person says a clock time: "8 pm", "11:30 am"."""
    return at.strftime("%I:%M %p").lstrip("0").replace(":00", "").lower()
