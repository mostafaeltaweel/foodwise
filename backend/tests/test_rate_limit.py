"""Offline unit tests for the bounded in-memory sliding-window rate limiter."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.rate_limit import (
    RateLimitExceededError,
    SlidingWindowRateLimiter,
    enforce_ip_rate_limit,
    enforce_user_rate_limit,
    extract_client_ip,
)


def _fake_request(
    *,
    xff: str | None = None,
    client_host: str | None = "10.0.0.1",
) -> SimpleNamespace:
    headers = {"x-forwarded-for": xff} if xff is not None else {}
    client = SimpleNamespace(host=client_host) if client_host is not None else None
    return SimpleNamespace(headers=headers, client=client)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_requests": 0},
        {"max_requests": 1, "window_seconds": 0},
        {"max_requests": 1, "window_seconds": -1},
        {"max_requests": 1, "max_keys": 0},
    ],
)
def test_limiter_rejects_invalid_configuration(kwargs: dict[str, int | float]) -> None:
    with pytest.raises(ValueError):
        SlidingWindowRateLimiter(**kwargs)


@pytest.mark.parametrize("raw_retry", [0, -3])
def test_rate_limit_exceeded_error_clamps_minimum_retry_after(raw_retry: int) -> None:
    exc = RateLimitExceededError(raw_retry)
    assert exc.retry_after_seconds == 1
    assert "1 ثانية" in str(exc)


def test_extract_client_ip_uses_rightmost_xff_and_fallbacks() -> None:
    assert (
        extract_client_ip(_fake_request(xff="1.1.1.1, 198.51.100.77"))
        == "198.51.100.77"
    )
    assert (
        extract_client_ip(_fake_request(xff=" 1.1.1.1 , 198.51.100.77 , "))
        == "198.51.100.77"
    )
    overlong_ip = "2001:db8:" + "a" * 80
    assert len(extract_client_ip(_fake_request(xff=overlong_ip))) == 64
    assert extract_client_ip(_fake_request(xff="   ,   ", client_host="203.0.113.5")) == "203.0.113.5"
    assert extract_client_ip(_fake_request(xff=None, client_host="203.0.113.5")) == "203.0.113.5"
    assert extract_client_ip(_fake_request(xff=None, client_host=None)) == "unknown"


def test_sliding_window_enforces_quota_computes_retry_after_and_recovers() -> None:
    now = [100.0]
    limiter = SlidingWindowRateLimiter(
        max_requests=3,
        window_seconds=60.0,
        max_keys=16,
        clock=lambda: now[0],
    )

    for _ in range(3):
        limiter.enforce("user:a")
        now[0] += 10.0  # hits at 100.0, 110.0, 120.0; now = 130.0

    with pytest.raises(RateLimitExceededError) as exc_info:
        limiter.enforce("user:a")
    assert exc_info.value.retry_after_seconds == 30

    # At 160.0, oldest hit (100.0 <= 160.0 - 60.0) expires and slot reopens
    now[0] = 160.0
    limiter.enforce("user:a")
    assert limiter.tracked_keys_count == 1

    limiter.reset()
    assert limiter.tracked_keys_count == 0


def test_user_and_ip_rate_limit_helpers_isolate_callers_and_scopes() -> None:
    limiter = SlidingWindowRateLimiter(
        max_requests=1,
        window_seconds=60.0,
        clock=lambda: 500.0,
    )
    user_a, user_b = uuid4(), uuid4()

    enforce_user_rate_limit(user_a, limiter, scope="ai")
    with pytest.raises(RateLimitExceededError):
        enforce_user_rate_limit(user_a, limiter, scope="ai")

    # Separate user and separate scope are unaffected
    enforce_user_rate_limit(user_b, limiter, scope="ai")
    enforce_user_rate_limit(user_a, limiter, scope="other")

    req_one = _fake_request(xff="198.51.100.10")
    req_two = _fake_request(xff="198.51.100.20")
    enforce_ip_rate_limit(req_one, limiter, scope="barcode")
    with pytest.raises(RateLimitExceededError):
        enforce_ip_rate_limit(req_one, limiter, scope="barcode")

    enforce_ip_rate_limit(req_two, limiter, scope="barcode")
    enforce_ip_rate_limit(req_one, limiter, scope="ingredients")


def test_max_keys_cap_purges_expired_first_and_evicts_lru() -> None:
    now = [100.0]
    limiter = SlidingWindowRateLimiter(
        max_requests=2,
        window_seconds=60.0,
        max_keys=3,
        clock=lambda: now[0],
    )

    # k1 at t=100 expires at t=160; k2 and k3 at t=140 remain active
    assert limiter.check("k1") == (True, 0)
    now[0] = 140.0
    assert limiter.check("k2") == (True, 0)
    assert limiter.check("k3") == (True, 0)

    # At t=165, inserting k4 must purge expired k1 rather than active k2/k3
    now[0] = 165.0
    assert limiter.check("k4") == (True, 0)
    assert limiter.tracked_keys_count == 3

    # Touch k2 so k3 becomes LRU; inserting k5 must evict k3 (not k2)
    assert limiter.check("k2") == (True, 0)
    assert limiter.check("k2")[0] is False  # k2 still tracked & at max_requests=2
    assert limiter.check("k5") == (True, 0)
    assert limiter.tracked_keys_count == 3
    assert limiter.check("k2")[0] is False  # k2 preserved

    # Flooding 50 distinct keys never exceeds max_keys=3
    for idx in range(50):
        assert limiter.check(f"flood:{idx}") == (True, 0)
        assert limiter.tracked_keys_count <= 3
