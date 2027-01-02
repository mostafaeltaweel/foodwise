"""Lightweight, zero-dependency in-memory sliding-window rate limiter.

Designed for Render single-instance free/starter tier (512MB RAM):
- Thread-safe (`threading.Lock`) with bounded key count (`MAX_TRACKED_KEYS = 4096`)
  and expired/LRU eviction so abusive random traffic cannot exhaust memory.
- Uses the rightmost non-empty `X-Forwarded-For` hop (appended by Render's proxy)
  so clients cannot spoof leftmost headers while avoiding shared-proxy lockouts.
- Prefers `user:{user_id}` keys on authenticated routes (e.g. Gemini AI endpoints).
"""

from collections import OrderedDict, deque
from collections.abc import Callable
import math
import threading
import time
from uuid import UUID

from fastapi import Request

WINDOW_SECONDS: float = 60.0
MAX_TRACKED_KEYS: int = 4096

BARCODE_LIMIT_PER_MIN: int = 30
INGREDIENTS_LIMIT_PER_MIN: int = 60
AI_LIMIT_PER_MIN: int = 10


class RateLimitExceededError(Exception):
    """Raised when a caller exceeds their allowed sliding-window request quota."""

    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = max(1, int(retry_after_seconds))
        super().__init__(
            f"تم تجاوز الحد المسموح للطلبات؛ يرجى المحاولة بعد {self.retry_after_seconds} ثانية"
        )


def extract_client_ip(request: Request) -> str:
    """Return the trusted client IP from the rightmost X-Forwarded-For hop or socket."""
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        hops = [part.strip() for part in forwarded_for.split(",") if part.strip()]
        if hops:
            return hops[-1][:64]

    if request.client and request.client.host:
        return request.client.host.strip()[:64] or "unknown"
    return "unknown"


class SlidingWindowRateLimiter:
    """Bounded, thread-safe sliding-window rate limiter backed by OrderedDict + deque."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: float = WINDOW_SECONDS,
        max_keys: int = MAX_TRACKED_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1")

        self._max_requests = max_requests
        self._window_seconds = float(window_seconds)
        self._max_keys = max_keys
        self._clock = clock
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def tracked_keys_count(self) -> int:
        with self._lock:
            return len(self._buckets)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def _evict_if_needed(self, cutoff: float) -> None:
        if len(self._buckets) < self._max_keys:
            return

        expired_keys: list[str] = []
        for tracked_key, bucket in list(self._buckets.items()):
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                expired_keys.append(tracked_key)

        for tracked_key in expired_keys:
            del self._buckets[tracked_key]

        while len(self._buckets) >= self._max_keys:
            self._buckets.popitem(last=False)

    def check(self, key: str) -> tuple[bool, int]:
        """Record a request if under limit; return `(allowed, retry_after_seconds)`."""
        with self._lock:
            now = self._clock()
            cutoff = now - self._window_seconds

            bucket = self._buckets.get(key)
            if bucket is None:
                self._evict_if_needed(cutoff)
                bucket = deque()
                self._buckets[key] = bucket
            else:
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()

            self._buckets.move_to_end(key)

            if len(bucket) >= self._max_requests:
                retry_after = max(1, math.ceil((bucket[0] + self._window_seconds) - now))
                return False, retry_after

            bucket.append(now)
            return True, 0

    def enforce(self, key: str) -> None:
        """Raise `RateLimitExceededError` if `key` exceeds its current quota."""
        allowed, retry_after = self.check(key)
        if not allowed:
            raise RateLimitExceededError(retry_after)


barcode_limiter = SlidingWindowRateLimiter(max_requests=BARCODE_LIMIT_PER_MIN)
ingredients_limiter = SlidingWindowRateLimiter(max_requests=INGREDIENTS_LIMIT_PER_MIN)
ai_limiter = SlidingWindowRateLimiter(max_requests=AI_LIMIT_PER_MIN)


def enforce_ip_rate_limit(
    request: Request,
    limiter: SlidingWindowRateLimiter,
    *,
    scope: str,
) -> None:
    """Enforce a rate limit keyed by `{scope}:ip:{trusted_client_ip}`."""
    limiter.enforce(f"{scope}:ip:{extract_client_ip(request)}")


def enforce_user_rate_limit(
    user_id: UUID | str,
    limiter: SlidingWindowRateLimiter,
    *,
    scope: str,
) -> None:
    """Enforce a rate limit keyed by `{scope}:user:{user_id}`."""
    limiter.enforce(f"{scope}:user:{user_id}")


def reset_all_limiters() -> int:
    """Clear all in-memory rate-limit buckets and return cleared bucket count."""
    cleared = (
        barcode_limiter.tracked_keys_count
        + ingredients_limiter.tracked_keys_count
        + ai_limiter.tracked_keys_count
    )
    barcode_limiter.reset()
    ingredients_limiter.reset()
    ai_limiter.reset()
    return cleared
