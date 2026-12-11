"""Interactive SSH over an LCHP ``ssh`` stream.

LunaConn proxies its local sshd; LunaDash runs an AsyncSSH client on top of a
local socketpair that is pumped through the multiplexed stream.  The browser
only sees a small terminal WebSocket protocol.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from ..api.lunaconn import (
    WS_FORBIDDEN,
    WS_INTERNAL_ERROR,
    WS_VAULT_LOCKED,
    _authorize,
    _close_quietly,
)
from ..deps import COOKIE_NAME
from ..lchp.runtime import runtime
from ..models import Server
from ..security import vault

logger = logging.getLogger(__name__)
router = APIRouter(tags=["lunaconn"])


def _password(server: Server) -> str:
    if not vault.unlocked():
        raise RuntimeError("凭据库已锁定")
    if not server.password_enc:
        raise RuntimeError("未保存 SSH/RDP 密码，无法登录 SSH")
    try:
        return vault.decrypt_str(server.password_enc)
    except Exception as exc:
        raise RuntimeError("密码无法解密，请重新保存实例凭据") from exc


async def _pump_stream_to_socket(stream, sock: socket.socket) -> None:
    loop = asyncio.get_running_loop()
    try:
        while True:
            data = await stream.read(32768)
            if not data:
                break
            await loop.sock_sendall(sock, data)
    finally:
        with contextlib.suppress(Exception):
            sock.shutdown(socket.SHUT_WR)


async def _pump_socket_to_stream(sock: socket.socket, stream) -> None:
    loop = asyncio.get_running_loop()
    try:
        while True:
            data = await loop.sock_recv(sock, 32768)
            if not data:
                break
            await stream.write(data)
    finally:
        with contextlib.suppress(Exception):
            await stream.close()


@router.websocket("/ws/servers/{server_id}/ssh")
async def ssh_websocket(websocket: WebSocket, server_id: int) -> None:
    await websocket.accept()
    status, server = await asyncio.to_thread(
        _authorize, server_id, websocket.cookies.get(COOKIE_NAME)
    )
    if status != 0 or server is None:
        await _close_quietly(websocket, status)
        return
    if server.kind == "mock":
        await _close_quietly(websocket, WS_FORBIDDEN, "演示实例不支持 SSH")
        return
    if not vault.unlocked():
        await _close_quietly(websocket, WS_VAULT_LOCKED, "vault_locked")
        return

    try:
        import asyncssh  # type: ignore
    except ImportError:
        await _close_quietly(websocket, WS_INTERNAL_ERROR, "asyncssh missing")
        return

    try:
        password = _password(server)
    except RuntimeError as exc:
        await websocket.send_text(json.dumps({"type": "error", "message": str(exc)}, ensure_ascii=False))
        await _close_quietly(websocket, WS_INTERNAL_ERROR)
        return

    stream = None
    sock_a = sock_b = None
    conn = None
    try:
        stream = await runtime.open_ssh_stream(server.id, server.ssh_port or 22)
        sock_a, sock_b = socket.socketpair()
        sock_a.setblocking(False)
        sock_b.setblocking(False)
        bridge_in = asyncio.create_task(_pump_stream_to_socket(stream, sock_a), name="ssh-in")
        bridge_out = asyncio.create_task(_pump_socket_to_stream(sock_a, stream), name="ssh-out")

        conn = await asyncio.wait_for(
            asyncssh.connect(
                server.host or "127.0.0.1",
                port=server.ssh_port or 22,
                sock=sock_b,
                username=server.rdp_username or "root",
                password=password,
                known_hosts=None,
                login_timeout=15,
                preferred_auth=("password", "keyboard-interactive"),
            ),
            timeout=20,
        )
        command = "powershell.exe -NoLogo" if server.kind == "windows" else None
        try:
            if command:
                process = await conn.create_process(
                    command,
                    term_type="xterm-256color",
                    term_size=(100, 30),
                    encoding=None,
                )
            else:
                process = await conn.create_process(
                    term_type="xterm-256color",
                    term_size=(100, 30),
                    encoding=None,
                )
        except Exception:
            # Older Windows images may not expose powershell.exe over SSH;
            # fall back to the configured default shell.
            process = await conn.create_process(
                term_type="xterm-256color",
                term_size=(100, 30),
                encoding=None,
            )
        if server.kind == "windows":
            # Windows OpenSSH defaults to the OEM code page (936 on Chinese
            # systems); force UTF-8 before sending the ready message so the
            # browser and xterm decode Chinese output correctly.
            bootstrap = (
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                "$OutputEncoding=[Text.Encoding]::UTF8;"
                "chcp 65001 | Out-Null;"
                "if (Get-Variable PSStyle -ErrorAction SilentlyContinue) "
                "{ $PSStyle.OutputRendering='Ansi' };"
                "Clear-Host\r"
            )
            process.stdin.write(bootstrap.encode("utf-8"))
        await websocket.send_text(
            json.dumps(
                {
                    "type": "ready",
                    "server": {"id": server.id, "name": server.name, "host": server.host},
                    "user": server.rdp_username,
                },
                ensure_ascii=False,
            )
        )

        async def _stdout_pump() -> None:
            while True:
                data = await process.stdout.read(32768)
                if not data:
                    break
                await websocket.send_bytes(data)

        async def _stderr_pump() -> None:
            while True:
                data = await process.stderr.read(32768)
                if not data:
                    break
                await websocket.send_bytes(data)

        async def _stdin_pump() -> None:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    raise WebSocketDisconnect(message.get("code", 1000))
                raw = message.get("bytes")
                if raw:
                    process.stdin.write(raw)
                    with contextlib.suppress(Exception):
                        await process.stdin.drain()
                    continue
                text = message.get("text")
                if not text:
                    continue
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    process.stdin.write(text.encode("utf-8"))
                    continue
                if payload.get("type") == "resize":
                    cols = max(20, min(400, int(payload.get("cols", 100))))
                    rows = max(5, min(200, int(payload.get("rows", 30))))
                    with contextlib.suppress(Exception):
                        process.change_terminal_size(cols, rows)
                elif payload.get("type") == "ping":
                    await websocket.send_text(
                        json.dumps({"type": "pong", "t": payload.get("t")})
                    )

        tasks = [
            asyncio.create_task(_stdout_pump(), name="ssh-stdout"),
            asyncio.create_task(_stderr_pump(), name="ssh-stderr"),
            asyncio.create_task(_stdin_pump(), name="ssh-stdin"),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for task in (bridge_in, bridge_out):
            task.cancel()
        await asyncio.gather(bridge_in, bridge_out, return_exceptions=True)
        with contextlib.suppress(Exception):
            await websocket.send_text(json.dumps({"type": "exit", "code": 0}))
        await _close_quietly(websocket, 1000)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.info("LCHP SSH session for server %s failed: %s", server_id, exc)
        with contextlib.suppress(Exception):
            await websocket.send_text(
                json.dumps({"type": "error", "message": f"SSH 连接失败：{str(exc)[:240]}"}, ensure_ascii=False)
            )
        await _close_quietly(websocket, WS_INTERNAL_ERROR)
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()
        if stream is not None:
            with contextlib.suppress(Exception):
                await stream.close()
        for sock in (sock_a, sock_b):
            if sock is not None:
                with contextlib.suppress(Exception):
                    sock.close()
