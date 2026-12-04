"""Dynamic header-aware sliding-window rate limiter for Riot Games API.

Riot enforces two simultaneous rate-limit layers per routing host:
1. Application limits (`X-App-Rate-Limit` / `X-App-Rate-Limit-Count`)
2. Method/Endpoint limits (`X-Method-Rate-Limit` / `X-Method-Rate-Limit-Count`)

Header values use comma-separated `<count>:<window_seconds>` pairs, e.g. `20:1,100:120`.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Mapping


def parse_rate_limit_header(header_value: str | None) -> list[tuple[int, int]]:
    """Parse Riot rate-limit headers like '20:1,100:120' into [(20, 1), (100, 120)]."""
    if not header_value:
        return []
    result: list[tuple[int, int]] = []
    for part in header_value.split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        left, right = part.split(":", 1)
        try:
            count = int(left.strip())
            window = int(right.strip())
        except ValueError:
            continue
        if count > 0 and window > 0:
            result.append((count, window))
    return result


class _BucketState:
    """Tracks multi-window request timestamps and server-reported cooldowns for one scope."""

    def __init__(self, limits: list[tuple[int, int]] | None = None) -> None:
        self.limits: dict[int, int] = {}
        self.windows: dict[int, deque[float]] = {}
        self.blocked_until: float = 0.0
        if limits:
            self.set_limits(limits)

    def set_limits(self, limits: list[tuple[int, int]]) -> None:
        for max_count, window_sec in limits:
            self.limits[window_sec] = max_count
            self.windows.setdefault(window_sec, deque())

    def _prune(self, now: float) -> None:
        for window_sec, dq in self.windows.items():
            cutoff = now - window_sec
            while dq and dq[0] <= cutoff:
                dq.popleft()

    def required_wait(self, now: float) -> float:
        self._prune(now)
        wait = max(0.0, self.blocked_until - now)
        for window_sec, max_count in self.limits.items():
            dq = self.windows.setdefault(window_sec, deque())
            # Keep 1-request buffer on windows >= 10 requests to absorb clock jitter
            effective_limit = max_count - 1 if max_count >= 10 else max_count
            if len(dq) >= effective_limit and dq:
                oldest = dq[0]
                window_wait = (oldest + window_sec) - now + 0.05
                if window_wait > wait:
                    wait = window_wait
        return wait

    def record_request(self, now: float) -> None:
        for window_sec in self.limits:
            self.windows.setdefault(window_sec, deque()).append(now)

    def sync_server_counts(self, counts: list[tuple[int, int]], now: float) -> None:
        """Reconcile local deques if the server reports higher usage than locally tracked."""
        self._prune(now)
        for server_count, window_sec in counts:
            if window_sec not in self.limits:
                continue
            dq = self.windows.setdefault(window_sec, deque())
            if server_count > len(dq):
                # Backfill synthetic timestamps spaced conservatively near `now`
                deficit = server_count - len(dq)
                for _ in range(deficit):
                    dq.append(now)

    def set_cooldown(self, retry_after_seconds: float, now: float) -> None:
        until = now + max(1.0, retry_after_seconds) + 0.1
        if until > self.blocked_until:
            self.blocked_until = until


class RiotRateLimiter:
    """Thread-safe dual-layer (App + Method) dynamic rate limiter for Riot API."""

    def __init__(
        self,
        fallback_app_limits: list[tuple[int, int]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._fallback_app_limits = fallback_app_limits or [(18, 1), (95, 120)]
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._app_buckets: dict[str, _BucketState] = {}
        self._method_buckets: dict[tuple[str, str], _BucketState] = {}

    def _get_app_bucket(self, routing_host: str) -> _BucketState:
        bucket = self._app_buckets.get(routing_host)
        if bucket is None:
            bucket = _BucketState(self._fallback_app_limits)
            self._app_buckets[routing_host] = bucket
        return bucket

    def _get_method_bucket(self, routing_host: str, method_key: str) -> _BucketState:
        key = (routing_host, method_key)
        bucket = self._method_buckets.get(key)
        if bucket is None:
            bucket = _BucketState()
            self._method_buckets[key] = bucket
        return bucket

    def acquire(self, routing_host: str, method_key: str) -> float:
        """Block until both app and method buckets permit a request. Returns total wait time."""
        total_waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                app_bucket = self._get_app_bucket(routing_host)
                method_bucket = self._get_method_bucket(routing_host, method_key)
                wait = max(app_bucket.required_wait(now), method_bucket.required_wait(now))
                if wait <= 0.0:
                    app_bucket.record_request(now)
                    method_bucket.record_request(now)
                    return total_waited
            self._sleeper(wait)
            total_waited += wait

    def update_from_headers(
        self,
        routing_host: str,
        method_key: str,
        headers: Mapping[str, str],
        status_code: int = 200,
    ) -> float | None:
        """Update dynamic limits & server counts from Riot response headers.

        Returns Retry-After seconds if HTTP 429 was received, else None.
        """
        lower_headers = {k.lower(): v for k, v in headers.items()}
        app_limits = parse_rate_limit_header(lower_headers.get("x-app-rate-limit"))
        app_counts = parse_rate_limit_header(lower_headers.get("x-app-rate-limit-count"))
        method_limits = parse_rate_limit_header(lower_headers.get("x-method-rate-limit"))
        method_counts = parse_rate_limit_header(lower_headers.get("x-method-rate-limit-count"))
        limit_type = lower_headers.get("x-rate-limit-type", "").lower()

        retry_after: float | None = None
        if "retry-after" in lower_headers:
            try:
                retry_after = float(lower_headers["retry-after"])
            except ValueError:
                retry_after = None

        with self._lock:
            now = self._clock()
            app_bucket = self._get_app_bucket(routing_host)
            method_bucket = self._get_method_bucket(routing_host, method_key)

            if app_limits:
                app_bucket.set_limits(app_limits)
            if app_counts:
                app_bucket.sync_server_counts(app_counts, now)

            if method_limits:
                method_bucket.set_limits(method_limits)
            if method_counts:
                method_bucket.sync_server_counts(method_counts, now)

            if status_code == 429:
                cooldown = retry_after if retry_after is not None else 5.0
                if limit_type == "method":
                    method_bucket.set_cooldown(cooldown, now)
                elif limit_type == "application":
                    app_bucket.set_cooldown(cooldown, now)
                else:
                    # Unknown or service limit: cool down both safely
                    app_bucket.set_cooldown(cooldown, now)
                    method_bucket.set_cooldown(cooldown, now)
                return cooldown

        return None
