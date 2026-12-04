"""LunaConn WebSocket: the only interactive remote-desktop transport.

Route: ``/ws/servers/{server_id}/lunaconn`` (no router prefix).

Wire protocol
-------------
Server -> client:
* text control frames: ``status``, ``ready``, ``stats``, ``error``, ``exit``,
  ``pong``
* binary desktop frames: ``<B B H H H H>`` (version=1, fmt 1=JPEG/2=PNG,
  x, y, width, height) followed by the encoded image bytes.

Client -> server:
* JSON: ``mouse``, ``key``, ``text``, ``ctrlaltdel``, ``refresh``,
  ``quality``, ``ping``.

Close codes: 4400 bad request, 4401 unauthenticated, 4403 forbidden,
4404 unknown server, 4423 vault locked, 4429 session conflict,
1011 upstream/internal error, 1000 normal end.
Authentication happens after ``accept()`` so custom close codes reach the
browser.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import struct

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from ..connectors import LunaConnError, LunaConnSession, open_session
from ..connectors.lunaconn import format_rdp_error, options_for_server
from ..db import SessionLocal
from ..deps import COOKIE_NAME, can_access_server
from ..models import Server, User
from ..security import TokenError, decode_token, vault

logger = logging.getLogger(__name__)

router = APIRouter(tags=["lunaconn"])

WS_BAD_REQUEST = 4400
WS_UNAUTHORIZED = 4401
WS_FORBIDDEN = 4403
WS_NOT_FOUND = 4404
WS_VAULT_LOCKED = 4423
WS_SESSION_BUSY = 4429
WS_INTERNAL_ERROR = 1011

MAX_SESSIONS = 8
MAX_MESSAGE_BYTES = 64 * 1024
OPEN_TIMEOUT = 45.0
FRAME_HEADER = struct.Struct("<BBHHHH")
FRAME_VERSION = 1
STATS_INTERVAL = 2.0

_sessions: dict[int, int] = {}
_session_lock = asyncio.Lock()


# --------------------------------------------------------------------------- #
# Authorization / session registry
# --------------------------------------------------------------------------- #


def _authorize(server_id: int, token: str | None) -> tuple[int, Server | None]:
    """Return ``(0, server)`` when allowed, otherwise ``(close_code, None)``."""
    if not token:
        return WS_UNAUTHORIZED, None
    try:
        claims = decode_token(token)
        user_id = int(claims["sub"])
        token_version = int(claims.get("tv", 0))
    except (TokenError, KeyError, TypeError, ValueError):
        return WS_UNAUTHORIZED, None

    # The DB session is closed before the long-lived websocket loop starts; the
    # scalar columns we need later are already loaded on the detached instance.
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is None or not user.enabled:
            return WS_UNAUTHORIZED, None
        if token_version != int(getattr(user, "token_version", 0) or 0):
            return WS_UNAUTHORIZED, None
        server = db.get(Server, server_id)
        if server is None:
            return WS_NOT_FOUND, None
        if not can_access_server(user, server):
            return WS_FORBIDDEN, None
        return 0, server


async def _acquire_session(server_id: int) -> tuple[bool, str]:
    async with _session_lock:
        if sum(_sessions.values()) >= MAX_SESSIONS:
            return False, "面板当前远程桌面会话数已达上限"
        if _sessions.get(server_id, 0) > 0:
            return False, "该实例已有进行中的远程桌面会话"
        _sessions[server_id] = 1
        return True, ""


async def _release_session(server_id: int) -> None:
    async with _session_lock:
        remaining = _sessions.get(server_id, 0) - 1
        if remaining > 0:
            _sessions[server_id] = remaining
        else:
            _sessions.pop(server_id, None)


# --------------------------------------------------------------------------- #
# WebSocket plumbing
# --------------------------------------------------------------------------- #


async def _close_quietly(ws: WebSocket, code: int, reason: str | None = None) -> None:
    with contextlib.suppress(Exception):
        await ws.close(code=code, reason=reason)


class _Sender:
    """Serialises concurrent text/binary sends on one WebSocket."""

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self._lock = asyncio.Lock()
        self.closed = False

    async def text(self, payload: dict) -> None:
        async with self._lock:
            if self.closed:
                return
            with contextlib.suppress(Exception):
                await self.ws.send_text(json.dumps(payload, ensure_ascii=False))

    async def raw_text(self, text: str) -> None:
        async with self._lock:
            if self.closed:
                return
            with contextlib.suppress(Exception):
                await self.ws.send_text(text)

    async def frame(self, data: bytes) -> None:
        async with self._lock:
            if self.closed:
                return
            with contextlib.suppress(Exception):
                await self.ws.send_bytes(data)


async def _send_status(sender: _Sender, phase: str, message: str) -> None:
    await sender.text({"type": "status", "phase": phase, "message": message})


# --------------------------------------------------------------------------- #
# Input pump
# --------------------------------------------------------------------------- #


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


async def _receive_inputs(session: LunaConnSession, sender: _Sender) -> None:
    ws = sender.ws
    while True:
        message = await ws.receive()
        kind = message.get("type")
        if kind == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000))
        if kind != "websocket.receive":
            continue
        raw = message.get("text")
        if raw is None:
            continue
        if len(raw) > MAX_MESSAGE_BYTES:
            continue
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue

        event = payload.get("type")
        if event == "mouse":
            action = payload.get("action")
            if action not in ("move", "down", "up", "wheel"):
                continue
            button = payload.get("button")
            if button not in ("left", "right", "middle"):
                button = "left"
            await session.pointer(
                action,
                _int(payload.get("x")),
                _int(payload.get("y")),
                button,
                _int(payload.get("delta")),
            )
        elif event == "key":
            code = payload.get("code")
            if isinstance(code, str) and 0 < len(code) <= 32:
                await session.key(code, bool(payload.get("down")))
        elif event == "text":
            value = payload.get("text")
            if isinstance(value, str) and value:
                await session.text(value[:4096])
        elif event == "ctrlaltdel":
            await session.ctrl_alt_del()
        elif event == "refresh":
            await session.refresh()
        elif event == "quality":
            session.set_quality(_int(payload.get("jpeg"), 72))
        elif event == "ping":
            await sender.text({"type": "pong", "t": payload.get("t")})


# --------------------------------------------------------------------------- #
# Frame pump
# --------------------------------------------------------------------------- #


async def _send_frames(session: LunaConnSession, sender: _Sender, target_fps: int) -> None:
    fps = max(1, min(30, target_fps or 12))
    interval = 1.0 / fps
    loop = asyncio.get_running_loop()
    session_start = loop.time()
    frames = 0
    total_bytes = 0
    window_bytes = 0
    window_frames = 0
    window_fps = 0.0
    window_kbps = 0.0
    last_stats = loop.time()
    last_window = last_stats

    while True:
        started = loop.time()
        frame = await session.next_frame(timeout=1.0)
        if frame is not None:
            payload = FRAME_HEADER.pack(
                FRAME_VERSION,
                frame.fmt,
                max(0, min(65535, frame.x)),
                max(0, min(65535, frame.y)),
                max(0, min(65535, frame.width)),
                max(0, min(65535, frame.height)),
            ) + frame.data
            await sender.frame(payload)
            frames += 1
            window_frames += 1
            total_bytes += len(frame.data)
            window_bytes += len(frame.data)

        now = loop.time()
        if now - last_window >= 1.0:
            window_fps = window_frames / max(0.001, now - last_window)
            window_kbps = window_bytes / 1024.0 / max(0.001, now - last_window)
            window_bytes = 0
            window_frames = 0
            last_window = now

        if now - last_stats >= STATS_INTERVAL:
            elapsed = max(0.001, now - last_stats)
            await sender.text(
                {
                    "type": "stats",
                    "fps": round(window_fps, 1),
                    "window_fps": round(window_fps, 1),
                    "kbps": round(window_kbps, 1),
                    "frames": frames,
                    "bytes": total_bytes,
                    "window_kbps": round(window_kbps, 1),
                    "elapsed": round(elapsed, 1),
                    "avg_fps": round(frames / max(0.001, now - session_start), 1),
                }
            )
            last_stats = now

        if session.is_closed():
            await sender.text({"type": "exit", "code": 0, "reason": "remote_closed"})
            await _close_quietly(sender.ws, 1000)
            return

        remaining = interval - (loop.time() - started)
        if remaining > 0:
            await asyncio.sleep(remaining)


# --------------------------------------------------------------------------- #
# Route
# --------------------------------------------------------------------------- #


async def _run_session(ws: WebSocket, server: Server) -> None:
    options = options_for_server(server)
    sender = _Sender(ws)

    await _send_status(sender, "connecting", "正在建立 RDP 会话…")
    try:
        session = await asyncio.wait_for(open_session(server, options), timeout=OPEN_TIMEOUT)
    except asyncio.TimeoutError:
        await sender.text({"type": "error", "message": "RDP 连接超时：目标主机无响应"})
        await _close_quietly(ws, WS_INTERNAL_ERROR)
        return
    except LunaConnError as exc:
        await sender.text({"type": "error", "message": str(exc)})
        await _close_quietly(ws, WS_INTERNAL_ERROR)
        return
    except Exception as exc:  # noqa: BLE001 - logged; message is sanitised upstream
        logger.exception("LunaConn connect failed for server %s", server.id)
        await sender.text({"type": "error", "message": format_rdp_error(exc)})
        await _close_quietly(ws, WS_INTERNAL_ERROR)
        return

    try:
        await sender.text(
            {
                "type": "ready",
                "mode": session.mode,
                "security": session.security or ("demo" if session.mode == "demo" else "rdp"),
                "width": session.width,
                "height": session.height,
                "fps": options.target_fps,
                "server": {
                    "id": server.id,
                    "name": server.name,
                    "kind": server.kind,
                    "host": server.host,
                    "port": server.port,
                },
            }
        )
        sender_task = asyncio.create_task(
            _send_frames(session, sender, options.target_fps), name="lunaconn-frames"
        )
        input_task = asyncio.create_task(
            _receive_inputs(session, sender), name="lunaconn-input"
        )
        try:
            _done, pending = await asyncio.wait(
                {sender_task, input_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(sender_task, input_task, return_exceptions=True)
        finally:
            sender.closed = True
            await session.close()
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("LunaConn session failed for server %s", server.id)
        await _close_quietly(ws, WS_INTERNAL_ERROR)


@router.websocket("/ws/servers/{server_id}/lunaconn")
async def lunaconn_websocket(websocket: WebSocket, server_id: int) -> None:
    await websocket.accept()

    status, server = await asyncio.to_thread(
        _authorize, server_id, websocket.cookies.get(COOKIE_NAME)
    )
    if status != 0 or server is None:
        await _close_quietly(websocket, status)
        return

    if server.kind != "mock" and not vault.unlocked():
        await _close_quietly(websocket, WS_VAULT_LOCKED, "vault_locked")
        return

    acquired, reason = await _acquire_session(server_id)
    if not acquired:
        await _close_quietly(websocket, WS_SESSION_BUSY, reason)
        return

    try:
        await _run_session(websocket, server)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("LunaConn websocket failed for server %s", server_id)
        await _close_quietly(websocket, WS_INTERNAL_ERROR)
    finally:
        await _release_session(server_id)
