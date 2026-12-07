"""Rate limits while Redis is away: still enforced, and without waiting for it every time."""

from __future__ import annotations

from typing import Any

from voice_platform.shared.rate_limit import RETRY_REDIS_SECONDS, RedisRateLimiter


class FakeRedis:
    def __init__(self) -> None:
        self.down = True
        self.tries = 0
        self.count = 0

    def pipeline(self, transaction: bool) -> Any:
        return self

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def incr(self, key: str) -> None: ...

    def expire(self, key: str, seconds: int, nx: bool) -> None: ...

    async def execute(self) -> tuple[int, bool]:
        self.tries += 1
        if self.down:
            raise TimeoutError
        self.count += 1
        return self.count, True


async def test_limits_hold_while_redis_is_down_and_return_to_it() -> None:
    redis, now = FakeRedis(), [100.0]
    limiter = RedisRateLimiter(redis, clock=lambda: now[0])  # type: ignore[arg-type]

    async def hit(key: str = "login:a") -> bool:
        return await limiter.hit(key, limit=2, window_seconds=60)

    assert [await hit(), await hit(), await hit()] == [True, True, False]
    assert await hit("login:b")  # counted per key
    assert redis.tries == 1  # only the first request waited for Redis

    now[0] += 61
    assert await hit()  # a new window
    assert redis.tries == 2

    redis.down = False
    now[0] += RETRY_REDIS_SECONDS
    assert await hit()
    assert redis.count == 1
