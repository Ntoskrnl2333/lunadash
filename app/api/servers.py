"""Server CRUD + WebRDP connection test (admin) with per-user grants."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..connectors import ConnectorError, test_connection
from ..connectors.webrdp import clamp_dimensions
from ..core.store import store
from ..db import get_db
from ..deps import require_admin
from ..models import Server, User
from ..schemas import ServerCreate, ServerUpdate
from ..security import vault

router = APIRouter(prefix="/servers", tags=["servers"])

_ALLOWED_KINDS = {"windows", "linux", "mock"}
_ONLY_CONNECTOR = "webrdp"


def _validate_kind(value: str) -> str:
    if value not in _ALLOWED_KINDS:
        raise HTTPException(status_code=422, detail="kind 必须为 windows/linux/mock")
    return value


def _validate_connector(value: str | None) -> str:
    if value is not None and value != _ONLY_CONNECTOR:
        raise HTTPException(
            status_code=422,
            detail="connector 只支持 webrdp（SSH/WinRM/Docker 连接器已移除）",
        )
    return _ONLY_CONNECTOR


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
        "rdp_username": srv.rdp_username,
        "rdp_domain": srv.rdp_domain,
        "rdp_width": srv.rdp_width,
        "rdp_height": srv.rdp_height,
        "rdp_ignore_cert": srv.rdp_ignore_cert,
        "has_password": bool(srv.password_enc),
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
    kind = _validate_kind(payload.kind)
    connector = _validate_connector(payload.connector)

    host = (payload.host or "").strip()
    public_ip = (payload.public_ip or "").strip()
    if kind != "mock" and not (host or public_ip):
        raise HTTPException(status_code=422, detail="真实实例需要填写 RDP 主机地址或公有 IP")
    if kind != "mock" and not (payload.rdp_username or "").strip():
        raise HTTPException(status_code=422, detail="真实实例需要填写 RDP 用户名")
    if kind != "mock" and payload.password and not vault.unlocked():
        raise HTTPException(status_code=423, detail="保存 RDP 密码前请先用主密码解锁凭据库")

    width, height = clamp_dimensions(payload.rdp_width, payload.rdp_height)
    srv = Server(
        name=payload.name.strip(),
        host=host or public_ip,
        port=payload.port or 3389,
        kind=kind,
        group=payload.group.strip(),
        connector=connector,
        instance_type=payload.instance_type or "2 vCPU / 4 GB",
        zone=payload.zone or "",
        public_ip=public_ip or host,
        rdp_username=(payload.rdp_username or "Administrator").strip() or "Administrator",
        rdp_domain=(payload.rdp_domain or "").strip(),
        rdp_width=width,
        rdp_height=height,
        rdp_ignore_cert=bool(payload.rdp_ignore_cert),
        enabled=True,
    )
    if kind != "mock" and payload.password:
        srv.password_enc = vault.encrypt_str(payload.password)
    db.add(srv)
    db.flush()

    if payload.allowed_user_ids:
        users = db.scalars(select(User).where(User.id.in_(payload.allowed_user_ids))).all()
        srv.allowed_users.extend(users)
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

    if payload.connector is not None:
        _validate_connector(payload.connector)
    if payload.kind is not None:
        _validate_kind(payload.kind)
    if payload.port is not None and not 1 <= payload.port <= 65535:
        raise HTTPException(status_code=422, detail="RDP 端口必须在 1–65535 之间")
    if payload.password:
        if not vault.unlocked():
            raise HTTPException(status_code=423, detail="修改 RDP 密码前请先解锁凭据库")
        srv.password_enc = vault.encrypt_str(payload.password)
    elif payload.password == "":
        srv.password_enc = None

    for field in (
        "name",
        "host",
        "port",
        "kind",
        "group",
        "enabled",
        "instance_type",
        "zone",
        "public_ip",
        "rdp_username",
        "rdp_domain",
        "rdp_ignore_cert",
    ):
        value = getattr(payload, field)
        if value is not None:
            setattr(srv, field, value)

    if payload.rdp_width is not None or payload.rdp_height is not None:
        srv.rdp_width, srv.rdp_height = clamp_dimensions(
            payload.rdp_width if payload.rdp_width is not None else srv.rdp_width,
            payload.rdp_height if payload.rdp_height is not None else srv.rdp_height,
        )

    if srv.kind != "mock" and not (srv.host or srv.public_ip):
        raise HTTPException(status_code=422, detail="真实实例需要填写 RDP 主机地址")
    if not (srv.rdp_username or "").strip():
        raise HTTPException(status_code=422, detail="RDP 用户名不能为空")

    srv.connector = _ONLY_CONNECTOR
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
    try:
        result = await test_connection(srv)
    except ConnectorError as exc:
        return {"ok": False, "detail": str(exc), "latency_ms": None}
    except Exception as exc:  # noqa: BLE001 - never expose a traceback to the UI
        return {"ok": False, "detail": f"测试失败：{str(exc)[:180]}", "latency_ms": None}
    return {
        "ok": result.ok,
        "detail": result.detail,
        "latency_ms": result.latency_ms,
        **result.extra,
    }
