"""What a call used, and what that cost.

Usage is measured per call (minutes, characters, tokens) and priced afterwards from a
versioned price book: a data file with effective dates, so a price change never needs a code
change and old calls keep the price that applied when they happened. Usage with no matching
price is still recorded; its cost is unknown (None) and the call total is marked incomplete.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any, Literal

UsageKind = Literal[
    "agent_minutes",  # the agent's time in the call on the media server
    "web_minutes",  # a browser caller's connection
    "sip_minutes",  # the media server's phone-line connection
    "phone_minutes",  # the carrier's phone line
    "stt_minutes",  # caller audio turned into text
    "tts_characters",  # text spoken by the agent
    "llm_input_tokens",
    "llm_cached_tokens",
    "llm_cache_write_tokens",
    "llm_output_tokens",
]

UNIT: dict[str, str] = {
    "agent_minutes": "minutes",
    "web_minutes": "minutes",
    "sip_minutes": "minutes",
    "phone_minutes": "minutes",
    "stt_minutes": "minutes",
    "tts_characters": "characters",
    "llm_input_tokens": "tokens",
    "llm_cached_tokens": "tokens",
    "llm_cache_write_tokens": "tokens",
    "llm_output_tokens": "tokens",
}

# What a typed-in price is for: a minute, a thousand characters, a million tokens.
UNIT_SIZE: dict[str, int] = {
    "stt_minutes": 1,
    "tts_characters": 1_000,
    "llm_input_tokens": 1_000_000,
    "llm_cached_tokens": 1_000_000,
    "llm_cache_write_tokens": 1_000_000,
    "llm_output_tokens": 1_000_000,
}


@dataclass(frozen=True)
class UsageLine:
    kind: UsageKind
    provider: str
    model: str
    quantity: Decimal


@dataclass(frozen=True)
class Rate:
    kind: str
    provider: str
    model: str
    price_usd: Decimal
    per: int
    effective_from: date


@dataclass(frozen=True)
class PricedLine:
    line: UsageLine
    rate: Rate | None

    @property
    def cost_usd(self) -> Decimal | None:
        if self.rate is None:
            return None
        return self.line.quantity * self.rate.price_usd / self.rate.per


@dataclass(frozen=True)
class CallCost:
    lines: tuple[PricedLine, ...]
    price_book_version: str

    @property
    def total_usd(self) -> Decimal:
        return sum((p.cost_usd or Decimal(0) for p in self.lines), Decimal(0))

    @property
    def complete(self) -> bool:
        """False when some usage has no price in the book (its cost is unknown)."""
        return all(p.rate is not None for p in self.lines)


class PriceBook:
    def __init__(self, version: str, rates: list[Rate]) -> None:
        self.version = version
        self._rates = rates

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PriceBook:
        rates = [
            Rate(
                kind=str(r["kind"]),
                provider=str(r["provider"]),
                model=str(r.get("model", "*")),
                price_usd=Decimal(str(r["price_usd"])),
                per=int(r.get("per", 1)),
                effective_from=date.fromisoformat(str(r["effective_from"])),
            )
            for r in data["rates"]
        ]
        if any(r.per <= 0 or r.price_usd < 0 for r in rates):
            raise ValueError("price book rates need per > 0 and a price of 0 or more")
        return cls(str(data["version"]), rates)

    @classmethod
    def load(cls, path: str | None = None) -> PriceBook:
        """The book at `path`, or the bundled one."""
        if path:
            text = Path(path).read_text(encoding="utf-8")
        else:
            text = (
                resources.files("voice_platform.usage")
                .joinpath("price_book.json")
                .read_text(encoding="utf-8")
            )
        return cls.from_dict(json.loads(text))

    def with_prices(self, prices: Iterable[tuple[str, str, Mapping[str, Any]]]) -> PriceBook:
        """This book plus prices typed in for a connected service: (provider, model, US dollars
        per unit for each kind of usage, with UNIT_SIZE units)."""
        own = [
            Rate(kind, provider, model, Decimal(str(usd)), UNIT_SIZE[kind], date.min)
            for provider, model, by_kind in prices
            for kind, usd in by_kind.items()
        ]
        typed = {(r.kind, r.provider, r.model) for r in own}
        listed = [r for r in self._rates if (r.kind, r.provider, r.model) not in typed]
        return PriceBook(self.version, [*own, *listed])

    def knows(self, kind: str, provider: str, model: str, at: datetime) -> bool:
        line = UsageLine(kind, provider, model, Decimal(1))  # type: ignore[arg-type]
        return self.rate_for(line, at) is not None

    def rate_for(self, line: UsageLine, at: datetime) -> Rate | None:
        """The newest rate in effect at `at`; a rate for the exact model beats a '*' rate."""
        day = at.date()
        candidates = [
            r
            for r in self._rates
            if r.kind == line.kind
            and r.provider == line.provider
            and r.model in (line.model, "*")
            and r.effective_from <= day
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda r: (r.model != "*", r.effective_from))

    def price(self, lines: list[UsageLine], at: datetime) -> CallCost:
        return CallCost(
            tuple(PricedLine(line, self.rate_for(line, at)) for line in lines), self.version
        )


def minutes(seconds: float) -> Decimal:
    return (Decimal(str(max(seconds, 0.0))) / 60).quantize(Decimal("0.0001"))


def call_usage(
    *,
    duration_seconds: float,
    channel: str,
    transport: str,
    stt: tuple[str, str, float] | None,
    tts: tuple[str, str, int] | None,
    llm: Sequence[tuple[str, str, int, int, int, int]],
) -> list[UsageLine]:
    """The usage lines for one call.

    transport: the media server ("livekit_cloud" or "livekit_self_hosted").
    stt: (provider, model, audio seconds). tts: (provider, model, characters).
    llm: (provider, model, input, cached, cache_write, output tokens) per model used.
    """
    mins = minutes(duration_seconds)
    lines: list[UsageLine] = [UsageLine("agent_minutes", transport, "*", mins)]
    if channel == "phone":
        lines.append(UsageLine("sip_minutes", transport, "*", mins))
        lines.append(UsageLine("phone_minutes", "byo_carrier", "*", mins))
    else:
        lines.append(UsageLine("web_minutes", transport, "*", mins))
    if stt and stt[2] > 0:
        lines.append(UsageLine("stt_minutes", stt[0], stt[1], minutes(stt[2])))
    if tts and tts[2] > 0:
        lines.append(UsageLine("tts_characters", tts[0], tts[1], Decimal(tts[2])))
    kinds: tuple[UsageKind, ...] = (
        "llm_input_tokens",
        "llm_cached_tokens",
        "llm_cache_write_tokens",
        "llm_output_tokens",
    )
    for provider, model, *counts in llm:
        for kind, count in zip(kinds, counts, strict=True):
            if count > 0:
                lines.append(UsageLine(kind, provider, model, Decimal(count)))
    return lines


def transport_provider(livekit_url: str) -> str:
    return "livekit_cloud" if ".livekit.cloud" in livekit_url else "livekit_self_hosted"
