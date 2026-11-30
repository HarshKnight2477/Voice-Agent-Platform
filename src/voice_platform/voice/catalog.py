"""The voices a business can choose from, with plain-language labels.

Curated from the local Kokoro voices (grades from Kokoro's own voice list, checked
2026-11-30): the best-sounding ones first, and the Hindi voices for Hindi-speaking callers.
Hosted voice providers add their own entries here later; the builder only sees this list.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    gender: Literal["female", "male"]
    accent: str
    languages: tuple[str, ...]
    recommended: bool = False


LOCAL_VOICES: tuple[Voice, ...] = (
    Voice("af_heart", "Asha", "female", "American English", ("en",), recommended=True),
    Voice("af_bella", "Bella", "female", "American English", ("en",), recommended=True),
    Voice("af_nicole", "Nicole", "female", "American English, soft", ("en",)),
    Voice("bf_emma", "Emma", "female", "British English", ("en",)),
    Voice("am_michael", "Michael", "male", "American English", ("en",), recommended=True),
    Voice("am_puck", "Puck", "male", "American English, lively", ("en",)),
    Voice("bm_george", "George", "male", "British English", ("en",)),
    Voice("hf_alpha", "Ananya", "female", "Hindi", ("hi", "en")),
    Voice("hf_beta", "Bhavna", "female", "Hindi", ("hi", "en")),
    Voice("hm_omega", "Omkar", "male", "Hindi", ("hi", "en")),
    Voice("hm_psi", "Pranav", "male", "Hindi", ("hi", "en")),
)

VOICES_BY_ID = {v.id: v for v in LOCAL_VOICES}
