"""Login / logout / session."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import COOKIE_NAME, get_current_user
from ..models import User
from ..schemas import LoginRequest, UserOut
from ..security import create_token, verify_password

router = APIRouter(tags=["auth"])


@router.post("/auth/login")
def login(req: LoginRequest, response: Response, db: Session = Depends(get_db)) -> UserOut:
    user = db.scalar(select(User).where(User.username == req.username.strip()))
    if user is None or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if not user.enabled:
        raise HTTPException(status_code=403, detail="账号已禁用")

    token = create_token(str(user.id), user.role)
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=12 * 3600,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return UserOut.model_validate(user)


@router.post("/auth/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/auth/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(user)
