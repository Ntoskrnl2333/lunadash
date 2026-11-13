"""First-run setup, vault init/unlock, bootstrap status."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db, init_db
from ..models import Server, User
from ..schemas import InitRequest, SetupStatus, UnlockRequest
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


def _seed_mock_servers(db: Session) -> None:
    """Create a few demo nodes so the dashboard works with zero infra."""
    specs = [
        ("web-01", "linux", "prod", "192.168.10.11", 22, "t3.micro", "ap-northeast-1a"),
        ("db-01", "linux", "prod", "192.168.10.12", 22, "m5.large", "ap-northeast-1c"),
        ("win-01", "windows", "office", "192.168.20.7", 5985, "t3.medium", "ap-northeast-1b"),
    ]
    for name, kind, group, host, port, itype, zone in specs:
        db.add(
            Server(
                name=name,
                host=host,
                port=port,
                kind=kind,
                group=group,
                connector="mock",  # simulated: driven by built-in mock agent
                instance_type=itype,
                zone=zone,
                public_ip=host,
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
    _seed_mock_servers(db)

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
        return {"ok": True}
    raise HTTPException(status_code=401, detail="主密码错误")


@router.post("/vault/lock")
def vault_lock() -> dict:
    vault.lock()
    return {"ok": True}
