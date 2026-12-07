from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from voice_platform.usage.limits import Limits, MonthUsage, month_bounds
from voice_platform.voice.livekit_worker import FULL, PlatformServer, worker_load


def test_the_month_is_the_businesss_own() -> None:
    # 20:00 UTC on 31 December is already January in India.
    start, end = month_bounds(datetime(2026, 12, 31, 20, tzinfo=UTC), "Asia/Kolkata")
    assert start.isoformat() == "2027-01-01T00:00:00+05:30"
    assert end.isoformat() == "2027-02-01T00:00:00+05:30"
    start, end = month_bounds(datetime(2026, 12, 31, 20, tzinfo=UTC), "UTC")
    assert (start.month, end.year, end.month) == (12, 2027, 1)
    assert month_bounds(datetime(2026, 5, 2, tzinfo=UTC), "Not/AZone")[0].month == 5


@pytest.mark.parametrize(
    ("limits", "used", "up"),
    [
        (Limits(monthly_minutes=100), 0.5, False),
        (Limits(monthly_budget_usd=Decimal(4)), 1.25, True),
        (Limits(monthly_minutes=100, monthly_budget_usd=Decimal(4)), 1.25, True),
        (Limits(), None, False),
    ],
)
def test_whichever_limit_is_closest_counts(limits: Limits, used: float | None, up: bool) -> None:
    now = datetime(2026, 12, 7, tzinfo=UTC)
    usage = MonthUsage(now, now, "UTC", 50.0, Decimal(5), limits)
    assert usage.used == used and usage.used_up is up


def test_a_worker_is_full_at_its_call_limit_or_when_the_processor_is_busy() -> None:
    assert worker_load(0.1, calls=7, max_calls=8) < FULL
    assert worker_load(0.1, calls=8, max_calls=8) >= FULL
    assert worker_load(0.9, calls=1, max_calls=8) >= FULL


def test_people_ringing_an_idle_worker_at_the_same_moment_are_all_taken() -> None:
    server = PlatformServer(num_idle_processes=1)
    server._worker_load, server._devmode, server._simulation = 0.05, False, False
    server._draining, server._reserved_slots = False, 0
    server._proc_pool = SimpleNamespace(processes=[])  # type: ignore[assignment]
    server.max_calls = 8
    taken = 0
    while server._is_available():
        server._reserved_slots += 1  # accepted, not started yet
        taken += 1
    assert taken == 8
