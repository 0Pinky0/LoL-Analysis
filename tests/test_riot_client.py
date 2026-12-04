"""Unit tests for RiotClient HTTP handling (auth error, 404, 429 retry)."""

from __future__ import annotations

import httpx
import pytest

from lol_analysis.clients.rate_limiter import RiotRateLimiter
from lol_analysis.clients.riot_api import RiotAuthError, RiotClient, RiotNotFoundError


def _noop_sleep(_: float) -> None:
    return None


def test_riot_client_handles_429_then_succeeds() -> None:
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        assert request.headers["X-Riot-Token"] == "RGAPI-test-key"
        if attempts["count"] == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "0", "X-Rate-Limit-Type": "method"},
                json={"status": {"message": "Rate limit exceeded", "status_code": 429}},
            )
        return httpx.Response(
            200,
            headers={
                "X-App-Rate-Limit": "20:1,100:120",
                "X-App-Rate-Limit-Count": "2:1,2:120",
            },
            json=["KR_1001", "KR_1002"],
        )

    limiter = RiotRateLimiter(sleeper=_noop_sleep)
    transport = httpx.MockTransport(handler)
    with RiotClient(
        api_key="RGAPI-test-key",
        rate_limiter=limiter,
        max_retries=2,
        transport=transport,
    ) as client:
        mids = client.get_match_ids_by_puuid("kr", "FAKE_PUUID", queue=1700, count=5)
        assert mids == ["KR_1001", "KR_1002"]
        assert attempts["count"] == 2


def test_riot_client_raises_auth_error_on_401() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"status": {"message": "Unknown apikey", "status_code": 401}},
        )

    transport = httpx.MockTransport(handler)
    with RiotClient(
        api_key="RGAPI-bad",
        rate_limiter=RiotRateLimiter(sleeper=_noop_sleep),
        transport=transport,
    ) as client:
        with pytest.raises(RiotAuthError) as exc_info:
            client.get_platform_status("kr")
        assert "RGAPI-bad" not in str(exc_info.value)


def test_riot_client_raises_not_found_on_404() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"status": {"message": "Data not found", "status_code": 404}},
        )

    transport = httpx.MockTransport(handler)
    with RiotClient(
        api_key="RGAPI-ok",
        rate_limiter=RiotRateLimiter(sleeper=_noop_sleep),
        transport=transport,
    ) as client, pytest.raises(RiotNotFoundError):
        client.get_match("kr", "KR_MISSING")
