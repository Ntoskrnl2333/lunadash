"""User management (admin): create operators, set role/grants/password."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user, get_visible_servers, require_admin
from ..models import Server, User
from ..schemas import UserOut
from ..security import hash_password

router = APIRouter(prefix="/users", tags=["users"])


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    role: str = "operator"  # admin | operator
    server_ids: list[int] = Field(default_factory=list)


class UserUpdate(BaseModel):
    password: str | None = None
    role: str | None = None
    enabled: bool | None = None
    server_ids: list[int] | None = None


def _user_out(u: User, server_ids: list[int]) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "role": u.role,
        "enabled": u.enabled,
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "server_ids": server_ids,
    }


@router.get("")
def list_users(
    user: User = Depends(require_admin), db: Session = Depends(get_db)
):
    users = db.scalars(select(User).order_by(User.id)).all()
    return [_user_out(u, [s.id for s in u.servers]) for u in users]


@router.post("")
def create_user(
    payload: UserCreate,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if payload.role not in {"admin", "operator"}:
        raise HTTPException(status_code=422, detail="role 必须为 admin/operator")
    if db.scalar(select(User).where(User.username == payload.username.strip())):
        raise HTTPException(status_code=409, detail="用户名已存在")

    u = User(
        username=payload.username.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        enabled=True,
    )
    db.add(u)
    db.flush()
    if payload.server_ids:
        u.servers = list(db.scalars(select(Server).where(Server.id.in_(payload.server_ids))).all())
    db.commit()
    return _user_out(u, payload.server_ids)


@router.patch("/{user_id}")
def update_user(
    user_id: int,
    payload: UserUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if u.id == admin.id and payload.enabled is False:
        raise HTTPException(status_code=400, detail="不能禁用自己")

    if payload.password is not None:
        u.password_hash = hash_password(payload.password)
        # A password reset must evict anyone holding an older token.
        u.token_version = int(getattr(u, "token_version", 0) or 0) + 1
    if payload.role is not None:
        if payload.role not in {"admin", "operator"}:
            raise HTTPException(status_code=422, detail="role 必须为 admin/operator")
        if u.id == admin.id and payload.role != "admin":
            raise HTTPException(status_code=400, detail="不能降级自己")
        u.role = payload.role
    if payload.enabled is not None:
        u.enabled = payload.enabled
        if not payload.enabled:
            u.token_version = int(getattr(u, "token_version", 0) or 0) + 1
    if payload.server_ids is not None:
        u.servers = list(db.scalars(select(Server).where(Server.id.in_(payload.server_ids))).all())
    db.commit()
    return _user_out(u, [s.id for s in u.servers])


@router.delete("/{user_id}")
def delete_user(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Delete a user. Guards: cannot delete yourself, cannot remove the last admin."""
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if u.id == admin.id:
        raise HTTPException(status_code=400, detail="不能删除当前登录账号")
    if u.role == "admin":
        admin_count = db.scalar(
            select(func.count()).select_from(User).where(User.role == "admin", User.enabled.is_(True))
        ) or 0
        if admin_count <= 1:
            raise HTTPException(status_code=400, detail="不能删除最后一个管理员")

    # secondary-table rows (server grants) are removed by SQLAlchemy on delete
    db.delete(u)
    db.commit()
    return {"ok": True}


@router.get("/me/servers")
def my_servers(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    servers = get_visible_servers(db, user)
    return [
        {
            "id": s.id,
            "name": s.name,
            "host": s.host,
            "kind": s.kind,
            "group": s.group,
            "online": s.online,
        }
        for s in servers
    ]
