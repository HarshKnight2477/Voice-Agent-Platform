"""The online services the platform knows how to talk to, and what each can do.

Checked against each service's own documentation on 2026-12-08. Prices are in
usage/price_book.json, voices in voice/catalog.py. Left out on purpose: OpenAI's
text-to-speech (its models are switched off in January 2027) and services that only sell
monthly plans. "custom" is any service that copies OpenAI's API.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, get_args

Job = Literal["listen", "speak", "think", "search"]
JOBS: tuple[Job, ...] = get_args(Job)
# The wire format of a service: most copy OpenAI's, the others have their own.
Style = Literal["openai", "sarvam", "deepgram", "anthropic"]


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    note: str = ""


@dataclass(frozen=True)
class Vendor:
    id: str
    name: str
    style: Style
    base_url: str
    key_url: str  # where to create a key
    about: str  # what it costs to start, and what to know before choosing it
    models: Mapping[Job, tuple[Model, ...]]
    # Jobs for which any other model of this service may be typed in.
    any_model: frozenset[Job] = field(default_factory=frozenset)
    # Requests a minute (or at once) a normal paid account gets, to estimate how many calls fit.
    limits: Mapping[Job, str] = field(default_factory=dict)


VENDORS: tuple[Vendor, ...] = (
    Vendor(
        id="sarvam",
        name="Sarvam AI",
        style="sarvam",
        base_url="https://api.sarvam.ai",
        key_url="https://dashboard.sarvam.ai",
        about=(
            "Indian company, made for Indian languages and mixed Hindi and English. Does all "
            "four jobs with one key. Starts with Rs 100 of free credit."
        ),
        models={
            "listen": (Model("saaras:v4", "Saaras v4", "Hindi, English and mixed speech"),),
            "speak": (Model("bulbul:v4-flash", "Bulbul v4 Flash", "Indian voices"),),
            "think": (
                Model("sarvam-105b-conversations", "Sarvam 105B Conversations", "Made for calls"),
                Model("sarvam-105b", "Sarvam 105B"),
            ),
            "search": (Model("embeddinggemma-2", "EmbeddingGemma 2"),),
        },
        any_model=frozenset({"think"}),
        limits={
            "listen": "150 requests a minute",
            "speak": "150 requests a minute",
            "think": "50 to 60 requests a minute",
            "search": "120 requests a minute",
        },
    ),
    Vendor(
        id="deepgram",
        name="Deepgram",
        style="deepgram",
        base_url="https://api.deepgram.com",
        key_url="https://console.deepgram.com",
        about=(
            "Listening and speaking, with Indian English and Hindi voices. Starts with $200 of "
            "free credit and no card, which covers a lot of testing."
        ),
        models={
            "listen": (Model("nova-3", "Nova-3", "Hindi mixed with English works too"),),
            "speak": (Model("flux", "Flux", "Indian English and Hindi voices"),),
        },
        limits={"listen": "50 requests at once", "speak": "15 requests at once"},
    ),
    Vendor(
        id="openai",
        name="OpenAI",
        style="openai",
        base_url="https://api.openai.com/v1",
        key_url="https://platform.openai.com/api-keys",
        about="Listening, thinking and document search. No free credit: add money first.",
        models={
            "listen": (Model("gpt-transcribe", "GPT Transcribe"),),
            "think": (Model("gpt-6-luna", "GPT-6 Luna", "Fast and cheap"),),
            "search": (Model("text-embedding-3-small", "Embedding 3 small"),),
        },
        any_model=frozenset({"think"}),
    ),
    Vendor(
        id="gemini",
        name="Google Gemini",
        style="openai",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        key_url="https://aistudio.google.com/apikey",
        about=(
            "Thinking and document search. Has a free tier for trying things out; on the free "
            "tier Google may use what is sent to improve its products, so turn on billing "
            "before real callers use it."
        ),
        models={
            "think": (
                Model("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite"),
                Model("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite", "Cheaper"),
            ),
            "search": (Model("gemini-embedding-2", "Gemini Embedding 2"),),
        },
        any_model=frozenset({"think"}),
    ),
    Vendor(
        id="groq",
        name="Groq",
        style="openai",
        base_url="https://api.groq.com/openai/v1",
        key_url="https://console.groq.com/keys",
        about=(
            "Very fast listening and thinking. The free plan allows too few requests a minute "
            "for real calls: use it for testing, or move to their paid plan."
        ),
        models={
            "listen": (
                Model("whisper-large-v3-turbo", "Whisper large v3 turbo", "Cheapest"),
                Model("whisper-large-v3", "Whisper large v3", "Better with accents"),
            ),
            "think": (
                Model("openai/gpt-oss-120b", "GPT-OSS 120B"),
                Model("openai/gpt-oss-20b", "GPT-OSS 20B", "Cheaper"),
            ),
        },
        any_model=frozenset({"think"}),
        limits={
            "listen": "20 requests a minute on the free plan",
            "think": "30 requests a minute on the free plan",
        },
    ),
    Vendor(
        id="anthropic",
        name="Anthropic",
        style="anthropic",
        base_url="https://api.anthropic.com",
        key_url="https://console.anthropic.com",
        about="Thinking only. Strong at following instructions, and costs more than the others.",
        models={"think": ()},
        any_model=frozenset({"think"}),
    ),
    Vendor(
        id="custom",
        name="Another service",
        style="openai",
        base_url="",
        key_url="",
        about=(
            "Any service or server of your own that copies OpenAI's API. Needs its address "
            "(usually ending in /v1) and the exact model names."
        ),
        models={"listen": (), "speak": (), "think": (), "search": ()},
        any_model=frozenset(JOBS),
    ),
)

VENDORS_BY_ID = {v.id: v for v in VENDORS}
