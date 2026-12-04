"""In-process rate limiting for the endpoints that must work before login.

LunaDash runs as a single FastAPI process, so a sliding window held in memory is
enough to stop online password guessing and scrypt amplification on
``/api/vault/unlock`` and ``/api/auth/login``. Counts are keyed by the direct
peer address, never by ``X-Forwarded-For`` (a client can forge that unless a
trusted proxy rewrites it).
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque

from fastapi import HTTPException, Request, status


class SlidingWindowLimiter:
    """Allow at most ``limit`` events per ``window`` seconds for one key."""

    def __init__(self, limit: int, window: float, max_keys: int = 4096) -> None:
        self.limit = max(1, int(limit))
        self.window = float(window)
        self.max_keys = max(64, int(max_keys))
        self._hits: dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> float:
        """Record one attempt. Return 0.0 when allowed, else seconds to wait."""
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                if len(self._hits) >= self.max_keys:
                    self._prune(cutoff)
                hits = self._hits.setdefault(key, deque())
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(0.25, self.window - (now - hits[0]))
            hits.append(now)
            return 0.0

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def _prune(self, cutoff: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or v[-1] < cutoff]:
            del self._hits[key]


def client_key(request: Request) -> str:
    client = request.client
    return client.host if client is not None else "unknown"


def _raise_429(wait: float) -> None:
    if wait <= 0:
        return
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="请求过于频繁，请稍后再试",
        headers={"Retry-After": str(max(1, int(wait + 0.999)))},
    )


def enforce_key(limiter: SlidingWindowLimiter, key: str) -> None:
    """Throttle an arbitrary key (e.g. a username) and raise 429 when over."""
    _raise_429(limiter.hit(key))


def enforce(limiter: SlidingWindowLimiter, request: Request) -> None:
    """Throttle the direct peer of ``request`` and raise 429 when over."""
    enforce_key(limiter, client_key(request))

# Login: generous per IP, tight per account (an account exists once an admin
# creates it; unknown usernames still pay the per-IP budget).
login_ip = SlidingWindowLimiter(limit=30, window=300)
login_user = SlidingWindowLimiter(limit=10, window=300)

# Vault unlock is expensive on purpose (scrypt), so allow very few tries.
unlock_ip = SlidingWindowLimiter(limit=10, window=300)

# First-run setup creates an admin and fixes the master password: one attempt
# per minute per source is plenty for the legitimate operator.
setup_ip = SlidingWindowLimiter(limit=5, window=600)
