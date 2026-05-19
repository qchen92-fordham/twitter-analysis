"""
Token-bucket inbound rate limiter.

Allows burst up to `capacity` tokens; refills at `rate` tokens/second.
Thread-safe via asyncio.Lock.
"""

from __future__ import annotations

import asyncio
import time


class TokenBucket:
    def __init__(self, rate: float, capacity: float) -> None:
        self._rate = rate          # tokens added per second
        self._capacity = capacity  # maximum tokens
        self._tokens = capacity    # start full
        self._last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, tokens: float = 1.0) -> bool:
        """
        Try to consume `tokens` from the bucket.
        Returns True if allowed, False if the bucket is empty (rate-limited).
        """
        async with self._lock:
            self._refill()
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_refill
        self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
        self._last_refill = now


# Global inbound limiter: 100 req/s, burst up to 100
_inbound_limiter: TokenBucket | None = None


def get_inbound_limiter(rate: int = 100) -> TokenBucket:
    global _inbound_limiter
    if _inbound_limiter is None:
        _inbound_limiter = TokenBucket(rate=rate, capacity=rate)
    return _inbound_limiter
