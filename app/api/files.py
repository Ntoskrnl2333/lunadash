"""File management through the LunaConn LCHP file service."""

from __future__ import annotations

import base64
import binascii

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from ..deps import get_current_user, get_server_or_403
from ..lchp.runtime import runtime
from ..models import Server, User
router = APIRouter(tags=["lunaconn"])


class FileOp(BaseModel):
    op: str = Field(min_length=1, max_length=32)
    path: str = ""
    to: str = ""
    data: str = ""
    root: str | None = None


async def _request(server: Server, payload: dict) -> dict:
    try:
        result = await runtime.file_request(server.id, payload)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LunaConn 文件服务不可用：{str(exc)[:180]}") from exc
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=str(result.get("error") or "文件操作失败"))
    return result


@router.get("/servers/{server_id}/files")
async def list_files(
    server_id: int,
    path: str = Query(".", max_length=1024),
    root: str | None = Query(None, max_length=128),
    server: Server = Depends(get_server_or_403),
) -> dict:
    return await _request(server, {"op": "list", "path": path, "root": root})


@router.get("/servers/{server_id}/files/roots")
async def list_roots(
    server_id: int,
    server: Server = Depends(get_server_or_403),
) -> dict:
    return await _request(server, {"op": "roots"})


@router.get("/servers/{server_id}/files/download")
async def download_file(
    server_id: int,
    path: str = Query(..., max_length=1024),
    root: str | None = Query(None, max_length=128),
    server: Server = Depends(get_server_or_403),
) -> Response:
    result = await _request(server, {"op": "read", "path": path, "root": root})
    try:
        data = base64.b64decode(str(result.get("data") or ""), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=502, detail="LunaConn 返回了损坏的文件内容") from exc
    name = path.replace("\\", "/").rsplit("/", 1)[-1] or "download.bin"
    name = name.replace('"', "").replace("\r", "").replace("\n", "")
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/servers/{server_id}/files")
async def file_operation(
    server_id: int,
    payload: FileOp,
    server: Server = Depends(get_server_or_403),
    user: User = Depends(get_current_user),
) -> dict:
    if payload.op in {"write", "mkdir", "delete", "rename"} and user.role != "admin":
        raise HTTPException(status_code=403, detail="文件写操作需要管理员权限")
    request = {"op": payload.op, "path": payload.path, "to": payload.to, "root": payload.root}
    if payload.data:
        request["data"] = payload.data
    return await _request(server, request)
