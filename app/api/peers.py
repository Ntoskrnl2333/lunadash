"""LunaConn peer (LCHP node) configuration and observability."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_admin
from ..lchp.runtime import runtime
from ..models import LunaPeer, Server, User
from ..schemas import PeerCreate, PeerUpdate
from ..security import vault

router = APIRouter(tags=["lunaconn"])

ALLOWED_SERVICES = {"control", "status", "ssh", "rdp", "file"}
ALLOWED_TRANSPORTS = {"tcp", "udp"}


def _clean_endpoints(values: list[str], allow_empty: bool = False) -> list[str]:
    endpoints: list[str] = []
    for value in values:
        value = (value or "").strip()
        if not value:
            continue
        if value not in endpoints:
            endpoints.append(value)
    if not endpoints and not allow_empty:
        raise HTTPException(status_code=422, detail="主动拨号节点至少需要一个端点，例如 10.0.0.12:17890")
    return endpoints


def _clean_transports(values: list[str]) -> list[str]:
    transports = [v for v in (values or []) if v in ALLOWED_TRANSPORTS]
    if not transports:
        raise HTTPException(status_code=422, detail="传输方式必须包含 tcp 或 udp")
    return transports


def _clean_services(values: list[str]) -> list[str]:
    services = [v for v in (values or []) if v in ALLOWED_SERVICES]
    if not services:
        raise HTTPException(status_code=422, detail="至少需要一个服务")
    return services


def _get_peer(db: Session, peer_id: int) -> LunaPeer:
    peer = db.get(LunaPeer, peer_id)
    if peer is None:
        raise HTTPException(status_code=404, detail="LunaConn 节点不存在")
    return peer


@router.get("/lunaconn/status")
def lchp_status(user: User = Depends(require_admin)) -> dict:
    return runtime.status()


@router.get("/lunaconn/peers")
def list_peers(
    user: User = Depends(require_admin), db: Session = Depends(get_db)
) -> list[dict]:
    rows = db.scalars(select(LunaPeer).order_by(LunaPeer.name, LunaPeer.id)).all()
    return [runtime.peer_summary(row) for row in rows]


@router.post("/lunaconn/peers")
def create_peer(
    payload: PeerCreate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    if not vault.unlocked():
        raise HTTPException(status_code=423, detail="保存 LunaConn PSK 前请先解锁凭据库")
    if db.scalar(select(LunaPeer).where(LunaPeer.node_id == payload.node_id)):
        raise HTTPException(status_code=409, detail="该 node_id 已存在")
    if payload.server_id is not None:
        if db.get(Server, payload.server_id) is None:
            raise HTTPException(status_code=422, detail="关联的实例不存在")
        if db.scalar(select(LunaPeer).where(LunaPeer.server_id == payload.server_id)):
            raise HTTPException(status_code=409, detail="该实例已绑定另一个 LunaConn 节点")
    peer = LunaPeer(
        node_id=payload.node_id.strip(),
        name=(payload.name or "").strip() or payload.node_id[:8],
        endpoints_json=json.dumps(
            _clean_endpoints(payload.endpoints, allow_empty=not payload.dial),
            ensure_ascii=False,
        ),
        transports_json=json.dumps(_clean_transports(payload.transports)),
        psk_enc=vault.encrypt_str(payload.psk),
        services_json=json.dumps(_clean_services(payload.services)),
        retry_interval=float(payload.retry_interval),
        enabled=bool(payload.enabled),
        dial=bool(payload.dial),
        server_id=payload.server_id,
    )
    db.add(peer)
    db.commit()
    db.refresh(peer)
    runtime.reload_peers()
    return runtime.peer_summary(peer)


@router.patch("/lunaconn/peers/{peer_id}")
def update_peer(
    peer_id: int,
    payload: PeerUpdate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    peer = _get_peer(db, peer_id)
    fields = payload.model_fields_set
    if "psk" in fields and payload.psk:
        if not vault.unlocked():
            raise HTTPException(status_code=423, detail="修改 LunaConn PSK 前请先解锁凭据库")
        peer.psk_enc = vault.encrypt_str(payload.psk)
    if "name" in fields and payload.name is not None:
        peer.name = payload.name.strip() or peer.node_id[:8]
    dial = payload.dial if "dial" in fields and payload.dial is not None else bool(peer.dial)
    if "endpoints" in fields and payload.endpoints is not None:
        peer.endpoints_json = json.dumps(
            _clean_endpoints(payload.endpoints, allow_empty=not dial),
            ensure_ascii=False,
        )
    if "transports" in fields and payload.transports is not None:
        peer.transports_json = json.dumps(_clean_transports(payload.transports))
    if "services" in fields and payload.services is not None:
        peer.services_json = json.dumps(_clean_services(payload.services))
    if "retry_interval" in fields and payload.retry_interval is not None:
        peer.retry_interval = float(payload.retry_interval)
    if "enabled" in fields and payload.enabled is not None:
        peer.enabled = bool(payload.enabled)
    if "dial" in fields and payload.dial is not None:
        peer.dial = bool(payload.dial)
        if not peer.dial:
            # Switching to receive-only is allowed to drop a now-unreachable
            # endpoint list; keep any existing address for documentation.
            pass
        else:
            endpoints = json.loads(peer.endpoints_json or "[]")
            if not endpoints:
                raise HTTPException(status_code=422, detail="主动拨号节点至少需要一个端点")
    if "server_id" in fields:
        if payload.server_id is not None:
            if db.get(Server, payload.server_id) is None:
                raise HTTPException(status_code=422, detail="关联的实例不存在")
            other = db.scalar(
                select(LunaPeer).where(
                    LunaPeer.server_id == payload.server_id, LunaPeer.id != peer.id
                )
            )
            if other is not None:
                raise HTTPException(status_code=409, detail="该实例已绑定另一个 LunaConn 节点")
        peer.server_id = payload.server_id
    db.commit()
    db.refresh(peer)
    runtime.reload_peers()
    return runtime.peer_summary(peer)


@router.delete("/lunaconn/peers/{peer_id}")
def delete_peer(
    peer_id: int,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    peer = _get_peer(db, peer_id)
    node_id = peer.node_id
    db.delete(peer)
    db.commit()
    if runtime.supervisor is not None:
        runtime.supervisor.remove_peer(node_id)
    return {"ok": True}


@router.post("/lunaconn/peers/{peer_id}/test")
async def test_peer(
    peer_id: int,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    peer = _get_peer(db, peer_id)
    return await runtime.test_peer(peer.node_id)


@router.post("/lunaconn/reload")
def reload_peers(user: User = Depends(require_admin)) -> dict:
    runtime.reload_peers()
    return {"ok": True, **runtime.status()}
