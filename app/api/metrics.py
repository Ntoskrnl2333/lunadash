"""Dashboard & metrics endpoints (operator sees only granted servers)."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..core.store import store
from ..db import get_db
from ..deps import get_current_user, get_visible_servers
from ..models import Server, User

router = APIRouter(tags=["dashboard"])

_SPARK_KEYS = ["cpu", "mem", "disk", "net_rx", "net_tx"]

_METRIC_META = {
    "cpu": {"label": "CPU", "unit": "%", "color": "#4e79a7"},
    "mem": {"label": "内存", "unit": "%", "color": "#f28e2b"},
    "disk": {"label": "磁盘", "unit": "%", "color": "#59a14f"},
    "net_rx": {"label": "网络下行", "unit": "KB/s", "color": "#e15759"},
    "net_tx": {"label": "网络上行", "unit": "KB/s", "color": "#76b7b2"},
}


def _server_card(srv: Server, with_spark: bool = False) -> dict:
    latest = store.latest(srv.id)
    last_seen = store.last_seen(srv.id)
    sysinfo = {}
    try:
        sysinfo = json.loads(srv.sysinfo or "{}")
    except json.JSONDecodeError:
        pass
    card = {
        "id": srv.id,
        "name": srv.name,
        "host": srv.host,
        "kind": srv.kind,
        "group": srv.group,
        "online": srv.online,
        "sysinfo": sysinfo,
        "latest": latest,
    }
    if with_spark:
        card["spark"] = store.series(srv.id, metrics=_SPARK_KEYS, window=300, max_points=120)
    return card


@router.get("/dashboard")
def dashboard(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    series: int = Query(0, ge=0, le=1),
):
    """Compact live snapshot for every server the user may access.

    series=1 additionally returns decimated sparkline data per metric.
    """
    servers = get_visible_servers(db, user)
    return {
        "user": {"username": user.username, "role": user.role},
        "metric_meta": _METRIC_META,
        "servers": [_server_card(s, with_spark=bool(series)) for s in servers],
    }


@router.get("/servers/{server_id}/metrics")
def server_metrics(
    server_id: int,
    window: int = Query(300, ge=10, le=3600),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Time series for one server (authorization enforced)."""
    srv = db.get(Server, server_id)
    if srv is None:
        raise HTTPException(status_code=404, detail="服务器不存在")
    if user.role != "admin" and srv not in user.servers:
        raise HTTPException(status_code=403, detail="无权访问该服务器")

    series = store.series(server_id, window=window)
    return {
        "server_id": server_id,
        "online": srv.online,
        "metric_meta": _METRIC_META,
        "series": {
            key: [{"ts": ts, "v": v} for ts, v in pts] for key, pts in series.items()
        },
    }
