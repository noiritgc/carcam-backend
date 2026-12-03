"""In-process sliding-window rate limiter for single-container MVP deployment."""

from __future__ import annotations

import asyncio
import time
from collections import deque

from fastapi import Request

from app.errors import RateLimitExceededError


class SlidingWindowRateLimiter:
    """Limits requests per client key over a 60-second sliding window."""

    def __init__(self, *, max_requests_per_minute: int) -> None:
        self._limit = max_requests_per_minute
        self._window_seconds = 60.0
        self._hits: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def check(self, key: str, *, now: float | None = None) -> None:
        if self._limit <= 0:
            return
        ts = time.monotonic() if now is None else now
        cutoff = ts - self._window_seconds
        async with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._limit:
                retry_after = max(1, int(self._window_seconds - (ts - bucket[0])) + 1)
                raise RateLimitExceededError(
                    "Rate limit exceeded. Please retry shortly.",
                    headers={"Retry-After": str(retry_after)},
                )
            bucket.append(ts)


def extract_client_key(request: Request, user_id: str | None = None) -> str:
    """Resolve client identity from authenticated user_id or proxy-forwarded IP."""
    if user_id:
        return f"user:{user_id}"
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return f"ip:{first_ip}"
    host = request.client.host if request.client else "unknown"
    return f"ip:{host}"
