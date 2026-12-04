"""Riot Games official HTTP API client tailored for Arena match crawling."""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import quote

import httpx

from lol_analysis.clients.rate_limiter import RiotRateLimiter
from lol_analysis.config import Settings, platform_to_regional

logger = logging.getLogger(__name__)


class RiotAPIError(RuntimeError):
    def __init__(self, status_code: int, message: str, url: str) -> None:
        self.status_code = status_code
        self.url = url
        super().__init__(f"Riot API error {status_code} for {url}: {message}")


class RiotAuthError(RiotAPIError):
    """Raised on 401/403 when the API key is missing, expired, or invalid."""


class RiotNotFoundError(RiotAPIError):
    """Raised on 404 when an account or match does not exist."""


class RiotRateLimitError(RiotAPIError):
    """Raised when HTTP 429 persists after all retries."""


class RiotClient:
    """Synchronous HTTP/2-capable Riot API client with dynamic rate limiting and retries."""

    def __init__(
        self,
        api_key: str,
        rate_limiter: RiotRateLimiter | None = None,
        timeout_seconds: float = 20.0,
        max_retries: int = 4,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self.rate_limiter = rate_limiter or RiotRateLimiter()
        self.max_retries = max_retries
        self._client = httpx.Client(
            timeout=timeout_seconds,
            headers={
                "X-Riot-Token": self._api_key,
                "User-Agent": "LoL-Arena-Analysis/0.1",
                "Accept": "application/json",
            },
            transport=transport,
        )
        self.request_count = 0

    @classmethod
    def from_settings(cls, settings: Settings) -> RiotClient:
        api_key = settings.load_api_key()
        limiter = RiotRateLimiter(fallback_app_limits=settings.riot.fallback_rate_limits)
        return cls(
            api_key=api_key,
            rate_limiter=limiter,
            timeout_seconds=settings.riot.timeout_seconds,
            max_retries=settings.riot.max_retries,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> RiotClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _request_json(
        self,
        routing_host: str,
        path: str,
        method_key: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        url = f"https://{routing_host}.api.riotgames.com{path}"
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            self.rate_limiter.acquire(routing_host, method_key)
            try:
                resp = self._client.get(url, params=params)
                self.request_count += 1
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < self.max_retries:
                    backoff = min(2.0**attempt, 15.0)
                    logger.warning(
                        "Transient HTTP error on %s (%s). Retrying in %.1fs...",
                        path,
                        exc,
                        backoff,
                    )
                    time.sleep(backoff)
                    continue
                raise RiotAPIError(0, f"Network error: {exc}", url) from exc

            retry_after = self.rate_limiter.update_from_headers(
                routing_host=routing_host,
                method_key=method_key,
                headers=resp.headers,
                status_code=resp.status_code,
            )

            if resp.status_code == 200:
                return resp.json()

            if resp.status_code in (401, 403):
                detail = _extract_error_message(resp)
                raise RiotAuthError(
                    resp.status_code,
                    (
                        f"{detail} (Development API Key expires every 24h or becomes invalid "
                        "after regeneration; please refresh api-key.txt from Riot Developer Portal)"
                    ),
                    url,
                )

            if resp.status_code == 404:
                raise RiotNotFoundError(404, _extract_error_message(resp), url)

            if resp.status_code == 429:
                wait = retry_after if retry_after is not None else min(2.0 ** (attempt + 1), 30.0)
                if attempt < self.max_retries:
                    logger.warning(
                        "HTTP 429 on %s (type=%s). Waiting %.1fs before retry %d/%d",
                        path,
                        resp.headers.get("X-Rate-Limit-Type", "unknown"),
                        wait,
                        attempt + 1,
                        self.max_retries,
                    )
                    time.sleep(wait)
                    continue
                raise RiotRateLimitError(429, _extract_error_message(resp), url)

            if resp.status_code in (500, 502, 503, 504) and attempt < self.max_retries:
                backoff = min(2.0 ** (attempt + 1), 20.0)
                logger.warning(
                    "Riot server error %d on %s. Retrying in %.1fs...",
                    resp.status_code,
                    path,
                    backoff,
                )
                time.sleep(backoff)
                continue

            raise RiotAPIError(resp.status_code, _extract_error_message(resp), url)

        raise RiotAPIError(0, f"Unreachable retry failure: {last_error}", url)

    # --- Health Check ---

    def get_platform_status(self, platform: str) -> dict[str, Any]:
        host = platform.strip().lower()
        return self._request_json(host, "/lol/status/v4/platform-data", "lol_status_v4")

    # --- ACCOUNT-V1 (Regional routing) ---

    def get_account_by_riot_id(
        self,
        platform_or_regional: str,
        game_name: str,
        tag_line: str,
    ) -> dict[str, Any]:
        regional = _resolve_regional(platform_or_regional)
        encoded_name = quote(game_name.strip(), safe="")
        encoded_tag = quote(tag_line.strip(), safe="")
        return self._request_json(
            regional,
            f"/riot/account/v1/accounts/by-riot-id/{encoded_name}/{encoded_tag}",
            "account_v1_by_riot_id",
        )

    # --- LEAGUE-V4 (Platform routing; used to bootstrap active player seeds) ---

    def get_league_entries(
        self,
        platform: str,
        queue: str,
        tier: str,
        division: str,
        page: int = 1,
    ) -> list[dict[str, Any]]:
        host = platform.strip().lower()
        return self._request_json(
            host,
            f"/lol/league/v4/entries/{queue}/{tier.upper()}/{division.upper()}",
            "league_v4_entries",
            params={"page": page},
        )

    def get_apex_league(
        self,
        platform: str,
        apex_tier: str,
        queue: str = "RANKED_SOLO_5x5",
    ) -> dict[str, Any]:
        """Fetch challenger/grandmaster/master league list."""
        host = platform.strip().lower()
        tier_norm = apex_tier.strip().lower()
        endpoint_map = {
            "challenger": "challengerleagues",
            "grandmaster": "grandmasterleagues",
            "master": "masterleagues",
        }
        if tier_norm not in endpoint_map:
            raise ValueError(f"apex_tier must be one of {list(endpoint_map)}")
        return self._request_json(
            host,
            f"/lol/league/v4/{endpoint_map[tier_norm]}/by-queue/{queue}",
            f"league_v4_{tier_norm}",
        )

    # --- MATCH-V5 (Regional routing) ---

    def get_match_ids_by_puuid(
        self,
        platform_or_regional: str,
        puuid: str,
        *,
        queue: int | None = 1700,
        start: int = 0,
        count: int = 20,
        start_time: int | None = None,
        end_time: int | None = None,
        match_type: str | None = None,
    ) -> list[str]:
        regional = _resolve_regional(platform_or_regional)
        params: dict[str, Any] = {
            "start": max(0, start),
            "count": max(1, min(100, count)),
        }
        if queue is not None:
            params["queue"] = queue
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time
        if match_type is not None:
            params["type"] = match_type

        return self._request_json(
            regional,
            f"/lol/match/v5/matches/by-puuid/{puuid}/ids",
            "match_v5_ids_by_puuid",
            params=params,
        )

    def get_match(self, platform_or_regional: str, match_id: str) -> dict[str, Any]:
        regional = _resolve_regional(platform_or_regional)
        return self._request_json(
            regional,
            f"/lol/match/v5/matches/{match_id}",
            "match_v5_get_match",
        )


def _resolve_regional(platform_or_regional: str) -> str:
    norm = platform_or_regional.strip().lower()
    if norm in ("asia", "americas", "europe", "sea"):
        return norm
    return platform_to_regional(norm)


def _extract_error_message(resp: httpx.Response) -> str:
    try:
        payload = resp.json()
        if isinstance(payload, dict) and "status" in payload:
            msg = payload["status"].get("message")
            if msg:
                return str(msg)
    except Exception:
        pass
    return resp.text[:300]
