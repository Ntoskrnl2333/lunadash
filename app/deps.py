"""FastAPI dependencies: current user, role gates, vault gates, server access."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .models import Server, User
from .security import TokenError, decode_token, vault

COOKIE_NAME = "ld_token"


def _unauthorized(detail: str = "未登录或登录已过期") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        # allow Authorization: Bearer fallback (API clients / agent)
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token:
        raise _unauthorized()
    try:
        claims = decode_token(token)
    except TokenError as exc:
        raise _unauthorized(str(exc)) from exc
    try:
        user_id = int(claims["sub"])
        token_version = int(claims.get("tv", 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise _unauthorized("无效的登录凭据") from exc
    user = db.get(User, user_id)
    if user is None or not user.enabled:
        raise _unauthorized("用户不存在或已禁用")
    if token_version != int(getattr(user, "token_version", 0) or 0):
        raise _unauthorized("登录已失效，请重新登录")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def require_vault_unlocked() -> None:
    if not vault.exists():
        raise HTTPException(status_code=409, detail="凭据库尚未初始化")
    if not vault.unlocked():
        raise HTTPException(status_code=423, detail="凭据库已锁定，请先用主密码解锁")


def can_access_server(user: User, server: Server) -> bool:
    return user.role == "admin" or server in user.servers


def get_visible_servers(db: Session, user: User) -> list[Server]:
    if user.role == "admin":
        return list(db.scalars(select(Server).order_by(Server.name)).all())
    return list(user.servers)


def get_server_or_403(
    server_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> Server:
    server = db.get(Server, server_id)
    if server is None:
        raise HTTPException(status_code=404, detail="服务器不存在")
    if not can_access_server(user, server):
        raise HTTPException(status_code=403, detail="无权访问该服务器")
    return server
