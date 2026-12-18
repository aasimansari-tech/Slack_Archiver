"""Async token-bucket rate limiter with dynamic HTTP 429 Retry-After backoff."""

import asyncio
import time
from typing import Callable


class TokenBucketRateLimiter:
    """Thread/task-safe async token-bucket rate limiter for Slack Tier 4 (50 req/min)."""

    def __init__(
        self,
        rate_per_minute: int = 50,
        capacity: int | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if rate_per_minute <= 0:
            raise ValueError("rate_per_minute must be positive")
        self._rate_per_second = rate_per_minute / 60.0
        self._capacity = float(capacity if capacity is not None else rate_per_minute)
        self._tokens = self._capacity
        self._clock = clock or time.monotonic
        self._last_refill = self._clock()
        self._blocked_until = 0.0
        self._lock = asyncio.Lock()

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self._last_refill)
        self._tokens = min(self._capacity, self._tokens + elapsed * self._rate_per_second)
        self._last_refill = now

    async def acquire(self) -> None:
        """Wait until both any 429 cooldown has elapsed and a token is available."""
        while True:
            async with self._lock:
                now = self._clock()
                if now < self._blocked_until:
                    wait_seconds = self._blocked_until - now
                else:
                    self._refill(now)
                    if self._tokens >= 1.0:
                        self._tokens -= 1.0
                        return
                    wait_seconds = (1.0 - self._tokens) / self._rate_per_second
            await asyncio.sleep(wait_seconds)

    async def notify_rate_limited(self, retry_after_seconds: float) -> None:
        """Pause all callers for the Retry-After duration returned by HTTP 429."""
        delay = max(0.0, float(retry_after_seconds))
        async with self._lock:
            now = self._clock()
            self._blocked_until = max(self._blocked_until, now + delay)
            self._tokens = 0.0
            self._last_refill = now
