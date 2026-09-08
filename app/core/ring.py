"""In-memory ring buffers for real-time metrics (v1: no history persisted).

One ring per (server_id, metric). Points are (ts_epoch, value). Thread-safe via
a module lock; capacity derived from LUNADASH_RING_SECONDS.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from ..config import settings

Point = tuple[float, float]  # (ts, value)


class MetricStore:
    def __init__(self, ring_seconds: int | None = None) -> None:
        self.ring_seconds = ring_seconds or settings.ring_seconds
        self.maxlen = max(60, int(self.ring_seconds / max(settings.metric_interval_s, 0.5)) + 4)
        self._rings: dict[int, dict[str, deque[Point]]] = defaultdict(
            lambda: defaultdict(lambda: deque(maxlen=self.maxlen))
        )
        self._last_seen: dict[int, float] = {}
        self._lock = threading.Lock()

    # -- writers ----------------------------------------------------------- #
    def push(self, server_id: int, metrics: dict[str, float], ts: float | None = None) -> None:
        ts = ts if ts is not None else time.time()
        rings = self._rings[server_id]
        with self._lock:
            for key, value in metrics.items():
                if value is not None:
                    rings[key].append((ts, float(value)))
            self._last_seen[server_id] = ts

    def touch(self, server_id: int, ts: float | None = None) -> None:
        with self._lock:
            self._last_seen[server_id] = ts if ts is not None else time.time()

    # -- readers ----------------------------------------------------------- #
    def last_seen(self, server_id: int) -> float | None:
        return self._last_seen.get(server_id)

    def latest(self, server_id: int) -> dict[str, float]:
        with self._lock:
            rings = self._rings.get(server_id, {})
            return {k: q[-1][1] for k, q in rings.items() if q}

    def series(
        self, server_id: int, metrics: list[str] | None = None, window: int = 300, max_points: int = 600
    ) -> dict[str, list[Point]]:
        """Return per-metric point lists filtered to the last `window` seconds.

        Decimates so no metric exceeds max_points (older points dropped evenly).
        """
        now = time.time()
        cutoff = now - window
        with self._lock:
            rings = self._rings.get(server_id, {})
            wanted = metrics or list(rings.keys())
            out: dict[str, list[Point]] = {}
            for key in wanted:
                q = rings.get(key)
                if not q:
                    out[key] = []
                    continue
                pts = [p for p in q if p[0] >= cutoff]
                if len(pts) > max_points:
                    step = len(pts) / max_points
                    pts = [pts[int(i * step)] for i in range(max_points)]
                out[key] = pts
            return out
