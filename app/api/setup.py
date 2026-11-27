"""First-run setup, vault init/unlock, bootstrap status."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db, init_db
from ..models import Server, User
from ..schemas import InitRequest, SetupStatus, UnlockRequest
from ..lchp.runtime import runtime
from ..security import hash_password, vault

router = APIRouter(tags=["setup"])


@router.get("/setup/status", response_model=SetupStatus)
def setup_status(db: Session = Depends(get_db)) -> SetupStatus:
    admin_exists = db.scalar(select(func.count()).select_from(User).where(User.role == "admin")) > 0
    return SetupStatus(
        admin_created=admin_exists,
        vault_initialized=vault.exists(),
        vault_unlocked=vault.unlocked(),
    )


def _seed_demo_servers(db: Session) -> None:
    """Create a few LunaConn demo instances so the panel works with zero infra."""
    specs = [
        ("web-01", "prod", "192.168.10.11", "2 vCPU / 4 GB", "可用区 A"),
        ("db-01", "prod", "192.168.10.12", "8 vCPU / 16 GB", "可用区 B"),
        ("win-01", "office", "192.168.20.7", "4 vCPU / 8 GB", "默认"),
    ]
    for name, group, host, itype, zone in specs:
        db.add(
            Server(
                name=name,
                host=host,
                port=3389,
                kind="mock",
                group=group,
                instance_type=itype,
                zone=zone,
                public_ip=host,
                rdp_username="demo",
                rdp_width=1024,
                rdp_height=640,
                enabled=True,
            )
        )
    db.commit()


@router.post("/setup/init")
def setup_init(req: InitRequest, db: Session = Depends(get_db)) -> SetupStatus:
    admin_exists = db.scalar(select(func.count()).select_from(User).where(User.role == "admin")) > 0
    if admin_exists:
        raise HTTPException(status_code=409, detail="系统已初始化，管理员已存在")

    init_db()
    if not vault.exists():
        vault.init(req.master_password)

    db.add(
        User(
            username=req.admin_username.strip(),
            password_hash=hash_password(req.admin_password),
            role="admin",
            enabled=True,
        )
    )
    _seed_demo_servers(db)

    return SetupStatus(
        admin_created=True,
        vault_initialized=vault.exists(),
        vault_unlocked=vault.unlocked(),
    )


@router.post("/vault/unlock")
def vault_unlock(req: UnlockRequest) -> dict:
    if not vault.exists():
        raise HTTPException(status_code=409, detail="凭据库尚未初始化")
    if vault.unlock(req.master_password):
        runtime.reload_peers()
        return {"ok": True}
    raise HTTPException(status_code=401, detail="主密码错误")


@router.post("/vault/lock")
async def vault_lock() -> dict:
    await runtime.disconnect_all()
    vault.lock()
    return {"ok": True}
