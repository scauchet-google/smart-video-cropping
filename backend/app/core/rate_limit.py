from __future__ import annotations

import math
import threading
import time
from collections import deque

from fastapi import HTTPException


class TenantRateLimiter:
    """Thread-safe per-tenant sliding-window rate limiter returning HTTP 429."""

    def __init__(self, max_requests_per_minute: int) -> None:
        if max_requests_per_minute < 1:
            raise ValueError("max_requests_per_minute must be >= 1.")
        self._max_rpm = max_requests_per_minute
        self._window_sec = 60.0
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, tenant_id: str) -> None:
        """Record a request for tenant_id or raise HTTP 429 with Retry-After."""
        now = time.monotonic()
        cutoff = now - self._window_sec
        with self._lock:
            bucket = self._buckets.get(tenant_id)
            if bucket is None:
                bucket = deque()
                self._buckets[tenant_id] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self._max_rpm:
                retry_after = max(1, math.ceil(self._window_sec - (now - bucket[0])))
                raise HTTPException(
                    status_code=429,
                    detail="Rate limit exceeded",
                    headers={"Retry-After": str(retry_after)},
                )

            bucket.append(now)

            # Opportunistically prune empty stale tenant keys to prevent unbounded growth
            if len(self._buckets) > 1024:
                stale = [key for key, q in self._buckets.items() if not q or q[-1] <= cutoff]
                for key in stale:
                    del self._buckets[key]
