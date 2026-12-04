"""Call usage and cost: price book lookups, effective dates, unpriced usage, the worker's sums."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from voice_platform.runtime.llm import Usage
from voice_platform.shared.config import Settings
from voice_platform.usage.costing import (
    PriceBook,
    UsageLine,
    call_usage,
    minutes,
    transport_provider,
)
from voice_platform.voice.livekit_worker import call_cost, speech_used

AT = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def book(*rates: dict[str, object]) -> PriceBook:
    return PriceBook.from_dict({"version": "test-1", "rates": list(rates)})


def rate(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "kind": "llm_output_tokens",
        "provider": "acme",
        "model": "*",
        "price_usd": 10,
        "per": 1_000_000,
        "effective_from": "2026-01-01",
    }
    return {**base, **kw}


def test_newest_rate_in_effect_applies_and_old_calls_keep_old_prices() -> None:
    b = book(rate(price_usd=10), rate(price_usd=20, effective_from="2026-12-01"))
    line = UsageLine("llm_output_tokens", "acme", "m1", Decimal(500_000))
    assert b.price([line], AT).total_usd == Decimal(10)
    before = datetime(2026, 11, 30, tzinfo=UTC)
    assert b.price([line], before).total_usd == Decimal(5)
    assert b.rate_for(line, datetime(2025, 6, 1, tzinfo=UTC)) is None  # before any rate


def test_a_rate_for_the_exact_model_beats_the_wildcard() -> None:
    b = book(rate(price_usd=10), rate(model="m1", price_usd=2, effective_from="2025-01-01"))
    m1 = UsageLine("llm_output_tokens", "acme", "m1", Decimal(1_000_000))
    m2 = UsageLine("llm_output_tokens", "acme", "m2", Decimal(1_000_000))
    assert b.price([m1, m2], AT).total_usd == Decimal(12)


def test_usage_without_a_price_is_kept_but_the_total_is_incomplete() -> None:
    b = book(rate())
    priced = UsageLine("llm_output_tokens", "acme", "m1", Decimal(1_000_000))
    unknown = UsageLine("stt_minutes", "elsewhere", "x", Decimal(3))
    cost = b.price([priced, unknown], AT)
    assert not cost.complete
    assert cost.total_usd == Decimal(10)
    assert [p.cost_usd for p in cost.lines] == [Decimal(10), None]


def test_bad_rates_are_refused() -> None:
    for bad in (rate(per=0), rate(price_usd=-1)):
        try:
            book(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_phone_calls_use_the_line_and_web_calls_the_browser_connection() -> None:
    phone = call_usage(
        duration_seconds=90,
        channel="phone",
        transport="livekit_cloud",
        stt=("speaches", "w", 30.0),
        tts=("kokoro", "kokoro", 0),
        llm=[("ollama", "q", 100, 0, 0, 20)],
    )
    kinds = {(line.kind, line.provider): line.quantity for line in phone}
    assert kinds[("agent_minutes", "livekit_cloud")] == Decimal("1.5")
    assert kinds[("sip_minutes", "livekit_cloud")] == Decimal("1.5")
    assert kinds[("phone_minutes", "byo_carrier")] == Decimal("1.5")
    assert kinds[("stt_minutes", "speaches")] == Decimal("0.5")
    assert ("tts_characters", "kokoro") not in kinds  # nothing spoken, no line
    assert kinds[("llm_input_tokens", "ollama")] == 100
    assert ("llm_cached_tokens", "ollama") not in kinds
    web = call_usage(duration_seconds=60, channel="web", transport="x", stt=None, tts=None, llm=[])
    assert [line.kind for line in web] == ["agent_minutes", "web_minutes"]


def test_the_bundled_book_prices_the_local_stack_at_zero_and_livekit_cloud_per_minute() -> None:
    b = PriceBook.load()
    local = call_usage(
        duration_seconds=120,
        channel="phone",
        transport="livekit_self_hosted",
        stt=("speaches", "any", 40.0),
        tts=("kokoro", "kokoro", 300),
        llm=[("ollama", "qwen3:8b", 2000, 0, 0, 100)],
    )
    cost = b.price(local, AT)
    assert cost.complete and cost.total_usd == 0
    cloud = call_usage(
        duration_seconds=120, channel="web", transport="livekit_cloud", stt=None, tts=None, llm=[]
    )
    # 2 minutes x ($0.01 agent session + $0.0005 browser connection)
    assert b.price(cloud, AT).total_usd == Decimal("0.021")


def test_transport_and_minutes() -> None:
    assert transport_provider("wss://my-app.livekit.cloud") == "livekit_cloud"
    assert transport_provider("ws://127.0.0.1:7880") == "livekit_self_hosted"
    assert minutes(-5) == 0 and minutes(30) == Decimal("0.5")


def test_worker_sums_speech_usage_and_names_llm_models_by_tier() -> None:
    usage = [
        SimpleNamespace(type="stt_usage", audio_duration=12.5),
        SimpleNamespace(type="stt_usage", audio_duration=7.5),
        SimpleNamespace(type="tts_usage", characters_count=420),
        SimpleNamespace(type="llm_usage", input_tokens=999),
    ]
    assert speech_used(usage) == (20.0, 420)
    settings = Settings(
        _env_file=None,
        database_url="postgresql://u:p@127.0.0.1/db",
        redis_url="redis://127.0.0.1:6379/0",
        app_secret_key="k",
        llm_provider="ollama",
        llm_model_balanced="qwen3:8b",
    )
    cost = call_cost(
        settings,
        PriceBook.load(),
        channel="web",
        duration_seconds=60,
        model_usage=usage,
        usage_by_tier={"balanced": Usage(1200, 80, 0, 0)},
        at=AT,
    )
    lines = {(p.line.kind, p.line.model): p.line.quantity for p in cost.lines}
    assert lines[("llm_input_tokens", "qwen3:8b")] == 1200
    assert lines[("llm_output_tokens", "qwen3:8b")] == 80
    assert lines[("tts_characters", "kokoro")] == 420
    assert cost.complete and cost.total_usd == 0
