"""Fixed-window rate limiting backed by Redis (shared by every API process).

While Redis can't be reached, each process counts on its own: limits are looser (one count
per process) but never off, and requests don't wait for Redis to time out again and again.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from voice_platform.shared.logging import get_logger

log = get_logger(__name__)

RETRY_REDIS_SECONDS = 5.0
MAX_LOCAL_KEYS = 20_000


class RateLimiter(Protocol):
    async def hit(self, key: str, *, limit: int, window_seconds: int) -> bool:
        """Count one attempt. Return True if allowed, False if over the limit."""


class RedisRateLimiter:
    def __init__(
        self, redis: Redis, prefix: str = "rl", clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._redis = redis
        self._prefix = prefix
        self._clock = clock
        self._redis_again_at = 0.0
        self._local: dict[str, tuple[int, float]] = {}  # key -> (count, window end)

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> bool:
        if self._clock() >= self._redis_again_at:
            try:
                return await self._hit_redis(key, limit, window_seconds)
            except (RedisError, OSError) as exc:  # OSError includes TimeoutError
                log.error("rate_limit.redis_unavailable", error=type(exc).__name__)
                self._redis_again_at = self._clock() + RETRY_REDIS_SECONDS
        return self._hit_local(key, limit, window_seconds)

    async def _hit_redis(self, key: str, limit: int, window_seconds: int) -> bool:
        full_key = f"{self._prefix}:{key}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(full_key)
            pipe.expire(full_key, window_seconds, nx=True)
            count, _ = await pipe.execute()
        return int(count) <= limit

    def _hit_local(self, key: str, limit: int, window_seconds: int) -> bool:
        now = self._clock()
        if len(self._local) >= MAX_LOCAL_KEYS:
            self._local = {k: v for k, v in self._local.items() if v[1] > now}
            if len(self._local) >= MAX_LOCAL_KEYS:
                self._local.clear()  # bounded memory matters more than these counts
        count, ends = self._local.get(key, (0, 0.0))
        if ends <= now:
            count, ends = 0, now + window_seconds
        self._local[key] = (count + 1, ends)
        return count + 1 <= limit
