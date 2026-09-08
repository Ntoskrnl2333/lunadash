"""Server CRUD + connection test (admin) with per-user grants."""
from __future__ import annotations

import json
import socket
import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_visible_servers, require_admin
from ..models import Server, User
from ..schemas import ServerCreate, ServerUpdate
from ..security import vault
from ..core.store import store

router = APIRouter(prefix="/servers", tags=["servers"])


def serialize_server(srv: Server, with_latest: bool = False) -> dict:
    data = {
        "id": srv.id,
        "name": srv.name,
        "host": srv.host,
        "port": srv.port,
        "kind": srv.kind,
        "group": srv.group,
        "connector": srv.connector,
        "enabled": srv.enabled,
        "online": srv.online,
        "last_seen": srv.last_seen.isoformat() if srv.last_seen else None,
        "created_at": srv.created_at.isoformat() if srv.created_at else None,
        "allowed_user_ids": [u.id for u in srv.allowed_users],
        "allowed_users": [
            {"id": u.id, "username": u.username} for u in srv.allowed_users
        ],
    }
    try:
        data["sysinfo"] = json.loads(srv.sysinfo or "{}")
    except json.JSONDecodeError:
        data["sysinfo"] = {}
    if with_latest:
        data["latest"] = store.latest(srv.id)
    return data


@router.get("")
def list_servers(
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Admin: all servers. (Operators use /api/dashboard which filters by grants.)"""
    servers = db.scalars(select(Server).order_by(Server.name)).all()
    return [serialize_server(s, with_latest=True) for s in servers]


@router.post("")
def create_server(
    payload: ServerCreate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if payload.kind not in {"linux", "windows", "mock"}:
        raise HTTPException(status_code=422, detail="kind 必须为 linux/windows/mock")

    connector = payload.connector
    if payload.kind == "mock":
        connector = "mock"  # simulated nodes are driven by the built-in mock agent
    if connector not in {"ssh", "winrm", "docker", "mock"}:
        raise HTTPException(status_code=422, detail="connector 必须为 ssh/winrm/docker/mock")

    if payload.kind != "mock" and connector != "mock" and (
        payload.username or payload.password or payload.private_key
    ):
        if not vault.unlocked():
            raise HTTPException(status_code=423, detail="保存真实凭据前请先用主密码解锁凭据库")

    srv = Server(
        name=payload.name.strip(),
        host=payload.host.strip(),
        port=payload.port,
        kind=payload.kind,
        group=payload.group.strip(),
        connector=connector,
        enabled=True,
    )
    db.add(srv)
    db.flush()

    if payload.allowed_user_ids:
        users = db.scalars(select(User).where(User.id.in_(payload.allowed_user_ids))).all()
        srv.allowed_users.extend(users)

    # TODO(M2): store encrypted credentials (vault.encrypt_str) once connectors land.
    db.commit()
    return serialize_server(srv)


@router.patch("/{server_id}")
def update_server(
    server_id: int,
    payload: ServerUpdate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    srv = db.get(Server, server_id)
    if srv is None:
        raise HTTPException(status_code=404, detail="服务器不存在")

    for field in ("name", "host", "port", "kind", "group", "connector", "enabled"):
        value = getattr(payload, field)
        if value is not None:
            setattr(srv, field, value)
    if payload.allowed_user_ids is not None:
        users = db.scalars(select(User).where(User.id.in_(payload.allowed_user_ids))).all()
        srv.allowed_users = list(users)
    db.commit()
    return serialize_server(srv)


@router.delete("/{server_id}")
def delete_server(
    server_id: int,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    srv = db.get(Server, server_id)
    if srv is None:
        raise HTTPException(status_code=404, detail="服务器不存在")
    db.delete(srv)
    db.commit()
    return {"ok": True}


@router.post("/{server_id}/test")
def test_server(
    server_id: int,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    srv = db.get(Server, server_id)
    if srv is None:
        raise HTTPException(status_code=404, detail="服务器不存在")

    if srv.kind == "mock" or srv.connector == "mock":
        return {"ok": True, "detail": "模拟节点：连接成功", "latency_ms": 0}

    # Real connectors (ssh/winrm) arrive in M1. For now: TCP reachability probe.
    host, port = srv.host, srv.port
    if not host:
        return {"ok": False, "detail": "未配置主机地址"}
    t0 = time.time()
    try:
        with socket.create_connection((host, port), timeout=4):
            latency = int((time.time() - t0) * 1000)
        return {"ok": True, "detail": f"TCP 连接成功（{latency} ms）；完整认证待 M1 连接器", "latency_ms": latency}
    except OSError as exc:
        return {"ok": False, "detail": f"连接失败: {exc}", "latency_ms": None}
