"""First-run setup, vault init/unlock, bootstrap status."""
from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core import ratelimit
from ..db import get_db, init_db
from ..deps import require_admin
from ..models import Server, User
from ..schemas import InitRequest, SetupStatus, UnlockRequest
from ..lchp.runtime import runtime
from ..security import hash_password, vault

router = APIRouter(tags=["setup"])

# Serialises the first-run claim: without it, two concurrent callers both see
# "no admin" and both create one (the scrypt call widens the window).
_init_lock = threading.Lock()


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
    specs = [("web-01", "prod"), ("db-01", "prod"), ("win-01", "office")]
    for name, group in specs:
        db.add(
            Server(
                name=name,
                host="",
                port=3389,
                kind="mock",
                group=group,
                rdp_username="demo",
                rdp_width=1024,
                rdp_height=640,
                enabled=True,
            )
        )
    db.commit()


@router.post("/setup/init")
def setup_init(
    req: InitRequest, request: Request, db: Session = Depends(get_db)
) -> SetupStatus:
    ratelimit.enforce(ratelimit.setup_ip, request)
    username = req.admin_username.strip()
    if len(username) < 3:
        raise HTTPException(status_code=422, detail="管理员用户名至少 3 个字符")

    with _init_lock:
        admin_exists = (
            db.scalar(select(func.count()).select_from(User).where(User.role == "admin")) > 0
        )
        if admin_exists:
            raise HTTPException(status_code=409, detail="系统已初始化，管理员已存在")

        init_db()
        if not vault.exists():
            vault.init(req.master_password)

        db.add(
            User(
                username=username,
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
def vault_unlock(req: UnlockRequest, request: Request) -> dict:
    # The unlock form runs before login, so this route stays anonymous but is
    # throttled: every attempt costs ~100 ms of scrypt.
    ratelimit.enforce(ratelimit.unlock_ip, request)
    if not vault.exists():
        raise HTTPException(status_code=409, detail="凭据库尚未初始化")
    if vault.unlock(req.master_password):
        ratelimit.unlock_ip.reset(ratelimit.client_key(request))
        runtime.reload_peers()
        return {"ok": True}
    raise HTTPException(status_code=401, detail="主密码错误")


@router.post("/vault/lock")
async def vault_lock(user: User = Depends(require_admin)) -> dict:
    # Locking destroys every live RDP/SSH/file session: admin only.
    await runtime.disconnect_all()
    vault.lock()
    return {"ok": True}
