"""Login / logout / session."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..core import ratelimit
from ..db import get_db
from ..deps import COOKIE_NAME, get_current_user
from ..models import User
from ..schemas import LoginRequest, UserOut
from ..security import create_token, verify_password

router = APIRouter(tags=["auth"])


@router.post("/auth/login")
def login(
    req: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> UserOut:
    # Throttle before touching the database or bcrypt: an anonymous caller must
    # not get an unlimited password oracle nor a cheap CPU-exhaustion primitive.
    ratelimit.enforce(ratelimit.login_ip, request)
    username = req.username.strip()
    ratelimit.enforce_key(ratelimit.login_user, username)

    user = db.scalar(select(User).where(User.username == username))
    if user is None or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if not user.enabled:
        raise HTTPException(status_code=403, detail="账号已禁用")

    ratelimit.login_user.reset(username)
    token = create_token(str(user.id), user.role, token_version=user.token_version)
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=12 * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
    return UserOut.model_validate(user)


@router.post("/auth/logout")
def logout(
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    # Bumping the version invalidates every token issued before this logout;
    # without a per-session id that is the only way to make logout revoke.
    user.token_version = int(getattr(user, "token_version", 0) or 0) + 1
    db.commit()
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/auth/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(user)
