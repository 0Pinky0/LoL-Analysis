"""Unit tests for Riot dynamic rate limiter."""

from __future__ import annotations

from lol_analysis.clients.rate_limiter import RiotRateLimiter, parse_rate_limit_header


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_parse_rate_limit_header() -> None:
    assert parse_rate_limit_header("20:1,100:120") == [(20, 1), (100, 120)]
    assert parse_rate_limit_header(" 5:10 , invalid , 0:10 ") == [(5, 10)]
    assert parse_rate_limit_header(None) == []


def test_app_window_throttles_when_full() -> None:
    clock = FakeClock()
    limiter = RiotRateLimiter(
        fallback_app_limits=[(3, 1)],
        clock=clock,
        sleeper=clock.sleep,
    )

    for _ in range(3):
        assert limiter.acquire("asia", "match_v5_get_match") == 0.0

    waited = limiter.acquire("asia", "match_v5_get_match")
    assert waited > 0.9
    assert len(clock.slept) == 1


def test_header_sync_and_429_cooldown() -> None:
    clock = FakeClock()
    limiter = RiotRateLimiter(
        fallback_app_limits=[(20, 1), (100, 120)],
        clock=clock,
        sleeper=clock.sleep,
    )

    limiter.acquire("asia", "match_v5_get_match")
    cooldown = limiter.update_from_headers(
        routing_host="asia",
        method_key="match_v5_get_match",
        headers={
            "X-App-Rate-Limit": "20:1,100:120",
            "X-App-Rate-Limit-Count": "1:1,10:120",
            "X-Rate-Limit-Type": "application",
            "Retry-After": "4",
        },
        status_code=429,
    )
    assert cooldown == 4.0

    waited = limiter.acquire("asia", "match_v5_get_match")
    assert waited >= 4.0
