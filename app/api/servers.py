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
        "instance_id": srv.instance_id,
        "instance_type": srv.instance_type,
        "zone": srv.zone,
        "public_ip": srv.public_ip,
        "ssh_username": srv.ssh_username,
        "auth_type": srv.auth_type,
        "has_password": bool(srv.password_enc),
        "has_key": bool(srv.private_key_enc),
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
    if payload.auth_type not in {"password", "key"}:
        raise HTTPException(status_code=422, detail="auth_type 必须为 password/key")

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
        instance_type=payload.instance_type or "2 vCPU / 4 GB",
        zone=payload.zone or "",
        public_ip=(payload.public_ip or payload.host or "").strip(),
        ssh_username=(payload.username or "root").strip() or "root",
        auth_type=payload.auth_type,
        enabled=True,
    )
    db.add(srv)
    db.flush()

    if payload.allowed_user_ids:
        users = db.scalars(select(User).where(User.id.in_(payload.allowed_user_ids))).all()
        srv.allowed_users.extend(users)

    real_connector = payload.kind != "mock" and connector != "mock"
    if real_connector:
        if payload.password:
            srv.password_enc = vault.encrypt_str(payload.password)
        if payload.private_key:
            srv.private_key_enc = vault.encrypt_str(payload.private_key)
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
    for field in ("instance_type", "zone", "public_ip", "ssh_username"):
        value = getattr(payload, field)
        if value is not None:
            setattr(srv, field, value)
    if payload.auth_type is not None:
        if payload.auth_type not in {"password", "key"}:
            raise HTTPException(status_code=422, detail="auth_type 必须为 password/key")
        srv.auth_type = payload.auth_type
    if payload.password is not None or payload.private_key is not None:
        if not vault.unlocked():
            raise HTTPException(status_code=423, detail="修改凭据前请先解锁凭据库")
        if payload.password is not None:
            srv.password_enc = vault.encrypt_str(payload.password) if payload.password else None
        if payload.private_key is not None:
            srv.private_key_enc = vault.encrypt_str(payload.private_key) if payload.private_key else None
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
async def test_server(
    server_id: int,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    srv = db.get(Server, server_id)
    if srv is None:
        raise HTTPException(status_code=404, detail="服务器不存在")

    if srv.kind == "mock" or srv.connector == "mock":
        return {"ok": True, "detail": "模拟节点：连接成功", "latency_ms": 0}

    if srv.connector == "ssh":
        try:
            from ..connectors import ssh as ssh_connector
        except ImportError:
            ssh_connector = None
        if ssh_connector is not None:
            ok, detail = await ssh_connector.test_connection(srv)
            return {"ok": ok, "detail": detail, "latency_ms": None}

    # WinRM/docker connectors arrive in a later milestone: TCP reachability probe.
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
