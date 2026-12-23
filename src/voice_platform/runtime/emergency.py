"""Signs of a medical emergency in what the caller says, and the fixed answer to them.

Rules, not a model: the answer has to be the same every time and come at once. It errs on the
side of answering, so the wording also fits a caller who only mentions it in passing.
"""

from __future__ import annotations

import re

_SIGNS = re.compile(
    r"\b(chest pains?|pain in (my|his|her|the) chest|heart attack|"
    r"(can'?t|cannot|can not|unable to|not able to|trouble|difficulty|struggling to|hard to|not) "
    r"breath(e|ing)|stopped breathing|choking|"
    r"unconscious|not responding|won'?t wake up|collapsed|passed out|"
    r"(bleeding|blood)[^.?!]{0,20}(heavily|a lot|badly|won'?t stop|not stopping|everywhere)|"
    r"(heavy|severe|heavily) bleeding|won'?t stop bleeding|"
    r"having a (stroke|seizure)|seizures?|(face|mouth) (is )?droop\w*|slurred speech|"
    r"overdose\w*|took too many (pills|tablets)|swallowed (poison|bleach)|poison(ed|ing)|"
    r"suicid\w*|kill (myself|himself|herself)|end my life|"
    r"(throat|tongue) is (swelling|closing)|snake ?bite|severe burns?)\b",
    re.IGNORECASE,
)
_NOT_THIS = re.compile(r"\b(no|not having|without|don'?t have( any)?|isn'?t) $", re.IGNORECASE)


def is_emergency(text: str) -> bool:
    return any(not _NOT_THIS.search(text[: m.start()]) for m in _SIGNS.finditer(text))


def emergency_reply(number: str) -> str:
    spoken = " ".join(number) if number.isdigit() else number
    return (
        f"That could be an emergency. If it's happening now, please hang up and call {spoken}, "
        "or go to the nearest hospital. If it's not, tell me and I'll help you see a doctor."
    )
