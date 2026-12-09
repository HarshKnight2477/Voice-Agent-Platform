"""The voices a business can choose from, with plain-language labels.

The list depends on the service that speaks. The local Kokoro voices are curated (grades from
Kokoro's own voice list, checked 2026-11-30): the best-sounding ones first, and the Hindi
voices for Hindi-speaking callers. Voices of online services were taken from their
documentation on 2026-12-08.

An agent keeps the voice it was given. When the platform moves to another service, the agent
gets the nearest voice there (same language, then same gender) until somebody picks one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from voice_platform.connections.online import OnlineService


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

SARVAM_VOICES: tuple[Voice, ...] = (
    Voice("simran_en_customer", "Simran", "female", "Indian English", ("en",), recommended=True),
    Voice("ishita_en_customer", "Ishita", "female", "Indian English", ("en",)),
    Voice("neha_en_customer", "Neha", "female", "Indian English", ("en",)),
    Voice("dev_en_conversational", "Dev", "male", "Indian English", ("en",), recommended=True),
    Voice("deven_en_conversation", "Deven", "male", "Indian English", ("en",)),
    Voice("simran_enhi_customer", "Simran", "female", "Hindi and English", ("hi", "en")),
    Voice("ishita_enhi_customer", "Ishita", "female", "Hindi and English", ("hi", "en")),
    Voice("sunny_enhi_customer", "Sunny", "male", "Hindi and English", ("hi", "en")),
    Voice("ritu_hi_customer", "Ritu", "female", "Hindi", ("hi",)),
    Voice("aparna_hi_customer", "Aparna", "female", "Hindi", ("hi",)),
    Voice("shubh_hi_customer", "Shubh", "male", "Hindi", ("hi",)),
)

DEEPGRAM_VOICES: tuple[Voice, ...] = (
    Voice("flux-priya-en", "Priya", "female", "Indian English", ("en",), recommended=True),
    Voice("flux-meena-en", "Meena", "female", "Indian English", ("en",)),
    Voice("flux-rohan-en", "Rohan", "male", "Indian English", ("en",), recommended=True),
    Voice("flux-naveen-en", "Naveen", "male", "Indian English", ("en",)),
    Voice("flux-anjali-hi", "Anjali", "female", "Hindi", ("hi",)),
    Voice("flux-divya-hi", "Divya", "female", "Hindi", ("hi",)),
    Voice("flux-shreya-hi", "Shreya", "female", "Hindi", ("hi",)),
    Voice("flux-arjun-hi", "Arjun", "male", "Hindi", ("hi",)),
    Voice("flux-rahul-hi", "Rahul", "male", "Hindi", ("hi",)),
)

_ONLINE = {"sarvam": SARVAM_VOICES, "deepgram": DEEPGRAM_VOICES}
_GENDER = {v.id: v.gender for v in (*LOCAL_VOICES, *SARVAM_VOICES, *DEEPGRAM_VOICES)}


def voices_for(service: OnlineService | None) -> tuple[Voice, ...]:
    """The voices of the service that speaks (None: the local one)."""
    if service is None:
        return LOCAL_VOICES
    if service.vendor in _ONLINE:
        return _ONLINE[service.vendor]
    # Another service: the names that were typed in when it was connected.
    return tuple(
        Voice(str(name), str(name), "female", "", ("en", "hi"), recommended=i == 0)
        for i, name in enumerate(service.options.get("voices") or ())
    )


def pick_voice(voices: Sequence[Voice], wanted: str, language: str) -> str:
    """The agent's own voice, or the nearest one this service has."""
    if any(v.id == wanted for v in voices) or not voices:
        return wanted
    base = language.split("-")[0].lower()
    gender = _GENDER.get(wanted, "female")
    return max(voices, key=lambda v: (base in v.languages, v.gender == gender, v.recommended)).id
