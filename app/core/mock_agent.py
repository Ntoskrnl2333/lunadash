"""Built-in demo agent: synthesizes believable metrics for demo servers.

Runs as a daemon thread while the app is up. Every tick it loads enabled
``kind=mock`` (LunaConn demo) servers from the DB and pushes CPU/mem/disk/net
samples into the metric store, keeping them "online". Produces dynamic, noisy,
occasionally spiky series so the whole dashboard can be demoed with zero real
infrastructure.
"""
from __future__ import annotations

import json
import math
import random
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import select

from ..config import settings
from ..db import SessionLocal
from ..models import Server
from .store import store

_METRIC_KEYS = ("cpu", "mem", "disk", "net_rx", "net_tx")


def _sample_series(rng: random.Random, t: float) -> dict[str, float]:
    """Produce one metrics sample. Personality differs per server via rng seed."""
    base_cpu = rng.uniform(4, 55)
    amp_cpu = rng.uniform(3, 35)
    period = rng.uniform(40, 160)
    wave = math.sin(2 * math.pi * t / period) * amp_cpu
    noise = rng.gauss(0, 4)
    spike = 0.0
    if rng.random() < 0.01:  # occasional load spike
        spike = rng.uniform(40, 75)
    cpu = max(0.5, min(99.5, base_cpu + wave + noise + spike))

    mem_base = rng.uniform(25, 65)
    mem = max(5.0, min(99.0, mem_base + math.sin(2 * math.pi * t / (period * 3.1)) * 8 + rng.gauss(0, 0.6)))

    disk = max(1.0, min(99.0, rng.uniform(30, 80) + math.sin(2 * math.pi * t / (period * 7.0)) * 2))

    # Network in KB/s: mostly quiet bursts.
    if rng.random() < 0.12:
        rx = rng.uniform(300, 9000)
        tx = rx * rng.uniform(0.3, 1.2)
    else:
        rx = rng.uniform(0.5, 120)
        tx = rng.uniform(0.5, 60)

    return {
        "cpu": round(cpu, 2),
        "mem": round(mem, 2),
        "disk": round(disk, 2),
        "net_rx": round(rx, 2),
        "net_tx": round(tx, 2),
    }


class MockAgent(threading.Thread):
    """Feeds metrics for all mock servers every `interval` seconds."""

    def __init__(self, interval: float | None = None) -> None:
        super().__init__(name="lunadash-mock-agent", daemon=True)
        self.interval = interval if interval is not None else settings.metric_interval_s
        self._stop = threading.Event()
        self._rngs: dict[int, random.Random] = {}
        self._epoch = time.time()

    def stop(self) -> None:
        self._stop.set()

    def _tick(self) -> None:
        db = SessionLocal()
        try:
            servers = db.scalars(
                select(Server).where(Server.kind == "mock", Server.enabled.is_(True))
            ).all()
            now = datetime.now(timezone.utc)
            ts = time.time()
            for srv in servers:
                rng = self._rngs.setdefault(srv.id, random.Random(srv.id * 7919))
                sample = _sample_series(rng, ts - self._epoch)
                store.push(srv.id, sample, ts)
                srv.online = True
                srv.last_seen = now
                if not srv.sysinfo or srv.sysinfo == "{}":
                    srv.sysinfo = json.dumps(
                        {
                            "hostname": f"demo-{srv.name}",
                            "os": "Windows (LunaConn demo)",
                            "arch": "x86_64",
                            "kernel": "10.0.26100-demo",
                            "cpu_cores": rng.choice([2, 4, 8, 16]),
                            "mem_total_gb": rng.choice([4, 8, 16, 32]),
                            "mock": True,
                        }
                    )
            db.commit()
        finally:
            db.close()

    def run(self) -> None:
        # small stagger so several servers don't all push at t=0
        time.sleep(0.5)
        while not self._stop.wait(self.interval):
            try:
                self._tick()
            except Exception as exc:  # pragma: no cover - keep the loop alive
                import traceback

                traceback.print_exc()
                print(f"[mock-agent] tick error: {exc!r}")
                continue
