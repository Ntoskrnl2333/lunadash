"""LunaConn: the panel's only remote-desktop session implementation.

The browser never speaks RDP. A server-side aardwolf client connects to the
target's 3389/TCP endpoint, consumes bitmap updates, repaints a local PIL
framebuffer and pushes coalesced dirty rectangles over a WebSocket. Mouse and
keyboard events from the browser are translated back into RDP input PDUs.

Security model
--------------
* The RDP password is stored as a Fernet blob in ``servers.password_enc`` and
  is only decrypted while the master-password vault is unlocked.
* RDP server certificates are usually self-signed in a LAN; ``rdp_ignore_cert``
  accepts them (documented intranet trust model). Turn it off for targets with
  a proper certificate chain.
* Error messages are sanitised before they reach the browser: they never
  include the password and are truncated to a useful length.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from typing import Any

from PIL import Image

from ..security import vault
from .types import (
    Frame,
    LunaConnError,
    LunaConnSession,
    LunaConnTest,
    SessionOptions,
)
from .lunaconn_demo import DemoDesktopSession

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 25.0
FIRST_FRAME_TIMEOUT = 45.0
PNG_AREA_THRESHOLD = 180_000  # lossless for text-sized regions

# Browser KeyboardEvent.code -> (PC/AT set-1 scan code, is_extended)
KEYMAP: dict[str, tuple[int, bool]] = {
    "Escape": (0x01, False),
    "Digit1": (0x02, False),
    "Digit2": (0x03, False),
    "Digit3": (0x04, False),
    "Digit4": (0x05, False),
    "Digit5": (0x06, False),
    "Digit6": (0x07, False),
    "Digit7": (0x08, False),
    "Digit8": (0x09, False),
    "Digit9": (0x0A, False),
    "Digit0": (0x0B, False),
    "Minus": (0x0C, False),
    "Equal": (0x0D, False),
    "Backspace": (0x0E, False),
    "Tab": (0x0F, False),
    "KeyQ": (0x10, False),
    "KeyW": (0x11, False),
    "KeyE": (0x12, False),
    "KeyR": (0x13, False),
    "KeyT": (0x14, False),
    "KeyY": (0x15, False),
    "KeyU": (0x16, False),
    "KeyI": (0x17, False),
    "KeyO": (0x18, False),
    "KeyP": (0x19, False),
    "BracketLeft": (0x1A, False),
    "BracketRight": (0x1B, False),
    "Enter": (0x1C, False),
    "ControlLeft": (0x1D, False),
    "KeyA": (0x1E, False),
    "KeyS": (0x1F, False),
    "KeyD": (0x20, False),
    "KeyF": (0x21, False),
    "KeyG": (0x22, False),
    "KeyH": (0x23, False),
    "KeyJ": (0x24, False),
    "KeyK": (0x25, False),
    "KeyL": (0x26, False),
    "Semicolon": (0x27, False),
    "Quote": (0x28, False),
    "Backquote": (0x29, False),
    "ShiftLeft": (0x2A, False),
    "Backslash": (0x2B, False),
    "KeyZ": (0x2C, False),
    "KeyX": (0x2D, False),
    "KeyC": (0x2E, False),
    "KeyV": (0x2F, False),
    "KeyB": (0x30, False),
    "KeyN": (0x31, False),
    "KeyM": (0x32, False),
    "Comma": (0x33, False),
    "Period": (0x34, False),
    "Slash": (0x35, False),
    "ShiftRight": (0x36, False),
    "NumpadMultiply": (0x37, False),
    "AltLeft": (0x38, False),
    "Space": (0x39, False),
    "CapsLock": (0x3A, False),
    "F1": (0x3B, False),
    "F2": (0x3C, False),
    "F3": (0x3D, False),
    "F4": (0x3E, False),
    "F5": (0x3F, False),
    "F6": (0x40, False),
    "F7": (0x41, False),
    "F8": (0x42, False),
    "F9": (0x43, False),
    "F10": (0x44, False),
    "NumLock": (0x45, False),
    "ScrollLock": (0x46, False),
    "Numpad7": (0x47, False),
    "Numpad8": (0x48, False),
    "Numpad9": (0x49, False),
    "NumpadSubtract": (0x4A, False),
    "Numpad4": (0x4B, False),
    "Numpad5": (0x4C, False),
    "Numpad6": (0x4D, False),
    "NumpadAdd": (0x4E, False),
    "Numpad1": (0x4F, False),
    "Numpad2": (0x50, False),
    "Numpad3": (0x51, False),
    "Numpad0": (0x52, False),
    "NumpadDecimal": (0x53, False),
    "IntlBackslash": (0x56, False),
    "F11": (0x57, False),
    "F12": (0x58, False),
    "NumpadEqual": (0x59, False),
    "NumpadEnter": (0x1C, True),
    "ControlRight": (0x1D, True),
    "NumpadDivide": (0x35, True),
    "PrintScreen": (0x37, True),
    "AltRight": (0x38, True),
    "Home": (0x47, True),
    "ArrowUp": (0x48, True),
    "PageUp": (0x49, True),
    "ArrowLeft": (0x4B, True),
    "ArrowRight": (0x4D, True),
    "End": (0x4F, True),
    "ArrowDown": (0x50, True),
    "PageDown": (0x51, True),
    "Insert": (0x52, True),
    "Delete": (0x53, True),
    "MetaLeft": (0x5B, True),
    "MetaRight": (0x5C, True),
    "ContextMenu": (0x5D, True),
}

_WINDOWS_ERRORS = {
    "0xc000006d": "RDP 认证失败：用户名或密码错误",
    "0xc000006a": "RDP 认证失败：密码错误",
    "0xc0000064": "RDP 认证失败：用户名不存在",
    "0xc0000234": "RDP 认证失败：账号已被锁定",
    "0xc0000072": "RDP 认证失败：账号已被禁用",
    "0xc000006e": "RDP 认证失败：账号登录受限",
    "0xc000041d": "RDP 认证失败：凭证被拒绝",
    "0xc000035d": "RDP 认证失败：NLA/CredSSP 协商失败",
}


def clamp_dimensions(width: Any, height: Any) -> tuple[int, int]:
    """Clamp a requested RDP desktop to a sane, 4-pixel-aligned size."""
    try:
        w = int(width)
    except (TypeError, ValueError):
        w = 1280
    try:
        h = int(height)
    except (TypeError, ValueError):
        h = 800
    w = max(640, min(1920, w))
    h = max(480, min(1200, h))
    w -= w % 4
    h -= h % 4
    return w, h


def options_for_server(server: Any, **overrides: Any) -> SessionOptions:
    width, height = clamp_dimensions(
        getattr(server, "rdp_width", 1280), getattr(server, "rdp_height", 800)
    )
    opts = SessionOptions(
        width=width,
        height=height,
        jpeg_quality=72,
        target_fps=12,
        ignore_cert=bool(getattr(server, "rdp_ignore_cert", True)),
    )
    for key, value in overrides.items():
        if hasattr(opts, key) and value is not None:
            setattr(opts, key, value)
    return opts


def format_rdp_error(exc: BaseException | str) -> str:
    """Turn an aardwolf/asyauth/OS exception into a safe operator message."""
    text = str(exc) if not isinstance(exc, str) else exc
    text = re.sub(r"\s+", " ", text).strip()
    lower = text.lower()

    for code, message in _WINDOWS_ERRORS.items():
        if code in lower:
            return message

    if any(token in lower for token in ("logon_failure", "logon failure", "access denied", "access is denied")):
        return "RDP 认证失败：用户名或密码错误"
    if "autologon" in lower:
        return "RDP 认证失败：用户名或密码错误（或目标未确认登录）"
    if "credssp" in lower:
        return f"RDP 认证失败（NLA/CredSSP）：{text[:160]}"
    if "certificate" in lower or "ssl" in lower or "tls" in lower:
        return f"RDP TLS 握手失败（可尝试关闭证书校验）：{text[:160]}"
    if isinstance(exc, asyncio.TimeoutError) or "timed out" in lower or "timeout" in lower:
        return "RDP 连接超时：请检查目标主机、端口和防火墙"
    if isinstance(exc, ConnectionRefusedError) or "refused" in lower:
        return "RDP 连接被拒绝：目标端口未开放或服务未启动"
    if "name or service not known" in lower or "getaddrinfo" in lower:
        return "RDP 连接失败：无法解析主机名"
    if not text:
        return "RDP 连接失败：未知错误"
    return f"RDP 连接失败：{text[:200]}"


def _decrypt_password(server: Any) -> str:
    if not vault.unlocked():
        raise LunaConnError("凭据库已锁定，请先用主密码解锁凭据库")
    if not getattr(server, "password_enc", None):
        raise LunaConnError("未配置 RDP 密码，请先编辑实例保存密码")
    try:
        return vault.decrypt_str(server.password_enc)
    except Exception as exc:  # InvalidToken and friends
        raise LunaConnError("RDP 密码无法解密，请重新保存实例凭据") from exc


def _security_name(connection: Any) -> str:
    proto = getattr(connection, "x224_protocol", None)
    name = getattr(proto, "name", None) or str(proto or "")
    name = name.upper()
    if "HYBRID" in name:
        return "nla"
    if "SSL" in name or "TLS" in name:
        return "tls"
    if "RDP" in name:
        return "rdp"
    return name.lower() if name else ""


class RDPDesktopSession:
    """A real RDP session with a local framebuffer and dirty-rect coalescing."""

    mode = "rdp"

    def __init__(self, server: Any, options: SessionOptions) -> None:
        self.server = server
        self.options = options
        self.width, self.height = clamp_dimensions(options.width, options.height)
        self.security = ""
        self._buffer = Image.new("RGB", (self.width, self.height), (0, 0, 0))
        self._conn: Any = None
        self._tunnel: Any = None
        self._reader_task: asyncio.Task | None = None
        self._closed = False
        self._first_paint = False
        self._dirty = False
        self._full_dirty = True
        self._box = [0, 0, 0, 0]
        self._dirty_evt = asyncio.Event()

    # -- lifecycle --------------------------------------------------------- #

    async def start(self) -> None:
        try:
            await self._connect()
            self._reader_task = asyncio.create_task(self._reader_loop(), name="lunaconn-reader")
            deadline = asyncio.get_running_loop().time() + FIRST_FRAME_TIMEOUT
            while not self._first_paint:
                if self._closed:
                    raise LunaConnError("RDP 会话在收到首帧前已断开")
                if asyncio.get_running_loop().time() > deadline:
                    raise LunaConnError(
                        "RDP 已连接但未收到桌面画面（目标可能停留在登录界面或会话被占用）"
                    )
                await asyncio.sleep(0.05)
            # Let the first burst of rectangles land before painting the screen.
            await asyncio.sleep(0.25)
            self._mark_full()
        except BaseException:
            await self.close()
            raise

    async def _connect(self) -> None:
        host = (getattr(self.server, "host", "") or "").strip()
        remote_host = host or (getattr(self.server, "name", "") or "lunaconn")
        if not getattr(self.server, "rdp_username", ""):
            raise LunaConnError("未配置 RDP 用户名")
        try:
            port = int(getattr(self.server, "port", 3389) or 3389)
        except (TypeError, ValueError) as exc:
            raise LunaConnError("RDP 端口无效") from exc
        if not 1 <= port <= 65535:
            raise LunaConnError("RDP 端口必须在 1–65535 之间")

        # All RDP bytes go through the LCHP hybrid port.  The panel opens a
        # loopback listener and the LunaConn peer proxies its local 3389.
        try:
            from ..lchp.runtime import runtime

            self._tunnel = await runtime.open_rdp_endpoint(
                int(getattr(self.server, "id", 0)), port
            )
        except Exception as exc:
            raise LunaConnError(f"LunaConn 节点不可用：{str(exc)[:180]}") from exc
        host, port = self._tunnel.host, self._tunnel.port

        password = _decrypt_password(self.server)
        domain = (getattr(self.server, "rdp_domain", "") or "").strip() or None
        username = (getattr(self.server, "rdp_username", "") or "").strip() or "Administrator"

        try:
            from aardwolf.commons.iosettings import RDPIOSettings
            from aardwolf.commons.queuedata.constants import VIDEO_FORMAT
            from aardwolf.commons.target import RDPTarget
            from aardwolf.connection import RDPConnection
            from asyauth.common.constants import asyauthSecret
            from asyauth.common.credentials.ntlm import NTLMCredential
        except ImportError as exc:  # pragma: no cover - dependency bootstrap
            raise LunaConnError("LunaConn 依赖未安装（aardwolf），请重新运行启动脚本") from exc

        settings = RDPIOSettings()
        settings.video_width = self.width
        settings.video_height = self.height
        settings.video_bpp_min = 16
        settings.video_bpp_max = 32
        settings.video_out_format = VIDEO_FORMAT.PIL
        settings.channels = []  # clipboard/file channels are not used by this UI
        settings.clipboard_use_pyperclip = False
        settings.autologon = True
        settings.autologon_confirm = True

        target = RDPTarget(
            ip=host,
            port=port,
            # Through the LCHP loopback tunnel the TCP peer is 127.0.0.1.
            # Aardwolf's TLS/negotiation path needs this to match the socket;
            # the original server.host is only used for display/credentials.
            hostname=host,
            timeout=10,
            domain=domain,
            unsafe_ssl=bool(getattr(self.server, "rdp_ignore_cert", True)),
            autologon=True,
            autologon_confirm=True,
        )
        credential = NTLMCredential(password, username, domain, asyauthSecret.PASSWORD)
        connection = RDPConnection(target, credential, settings)
        self._conn = connection
        try:
            _ok, err = await asyncio.wait_for(connection.connect(), timeout=CONNECT_TIMEOUT)
        except BaseException:
            self._conn = None
            try:
                await asyncio.wait_for(connection.terminate(), timeout=5)
            except BaseException:
                pass
            raise
        if err is not None:
            self._conn = None
            try:
                await asyncio.wait_for(connection.terminate(), timeout=5)
            except BaseException:
                pass
            raise LunaConnError(format_rdp_error(err)) from err
        self.security = _security_name(connection)

    async def _reader_loop(self) -> None:
        connection = self._conn
        if connection is None:
            return
        try:
            while not self._closed:
                try:
                    item = await asyncio.wait_for(connection.ext_out_queue.get(), timeout=60)
                except asyncio.TimeoutError:
                    continue
                if item is None:
                    break
                image = getattr(item, "data", None)
                if not isinstance(image, Image.Image):
                    continue
                try:
                    x = int(getattr(item, "x", 0))
                    y = int(getattr(item, "y", 0))
                    w = int(getattr(item, "width", 0))
                    h = int(getattr(item, "height", 0))
                except (TypeError, ValueError):
                    continue
                if w <= 0 or h <= 0:
                    continue
                if x >= self.width or y >= self.height:
                    continue
                if x < 0:
                    image = image.crop((-x, 0, w, h))
                    w += x
                    x = 0
                if y < 0:
                    image = image.crop((0, -y, w, h))
                    h += y
                    y = 0
                w = min(w, self.width - x)
                h = min(h, self.height - y)
                if w <= 0 or h <= 0:
                    continue
                if image.size != (w, h):
                    image = image.crop((0, 0, w, h))
                if image.mode != "RGB":
                    image = image.convert("RGB")
                self._buffer.paste(image, (x, y))
                self._mark_dirty(x, y, w, h)
                if not self._first_paint:
                    self._first_paint = True
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - protocol errors are logged
            logger.exception("LunaConn reader failed for server %s", getattr(self.server, "id", "?"))
        finally:
            if not self._closed:
                self._closed = True
                self._dirty_evt.set()

    # -- frames ------------------------------------------------------------ #

    def _mark_dirty(self, x: int, y: int, w: int, h: int) -> None:
        if not self._dirty:
            self._box = [x, y, x + w, y + h]
            self._dirty = True
        else:
            self._box[0] = min(self._box[0], x)
            self._box[1] = min(self._box[1], y)
            self._box[2] = max(self._box[2], x + w)
            self._box[3] = max(self._box[3], y + h)
        self._dirty_evt.set()

    def _mark_full(self) -> None:
        self._full_dirty = True
        self._dirty = True
        self._box = [0, 0, self.width, self.height]
        self._dirty_evt.set()

    def _take_box(self) -> tuple[int, int, int, int] | None:
        if not self._dirty:
            return None
        if self._full_dirty:
            box = (0, 0, self.width, self.height)
            self._full_dirty = False
        else:
            x0, y0, x1, y1 = self._box
            x0 = max(0, min(self.width, x0))
            y0 = max(0, min(self.height, y0))
            x1 = max(0, min(self.width, x1))
            y1 = max(0, min(self.height, y1))
            if x1 <= x0 or y1 <= y0:
                self._dirty = False
                return None
            box = (x0, y0, x1, y1)
        self._dirty = False
        self._box = [0, 0, 0, 0]
        self._dirty_evt.clear()
        return box

    def _encode(self, box: tuple[int, int, int, int]) -> tuple[int, bytes]:
        image = self._buffer.crop(box).convert("RGB")
        area = (box[2] - box[0]) * (box[3] - box[1])
        out = io.BytesIO()
        if area <= PNG_AREA_THRESHOLD:
            image.save(out, format="PNG", optimize=False)
            return 2, out.getvalue()
        quality = max(30, min(90, int(self.options.jpeg_quality)))
        image.save(out, format="JPEG", quality=quality, optimize=False)
        return 1, out.getvalue()

    async def next_frame(self, timeout: float) -> Frame | None:
        try:
            await asyncio.wait_for(self._dirty_evt.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        box = self._take_box()
        if box is None:
            return None
        fmt, data = await asyncio.to_thread(self._encode, box)
        return Frame(
            x=box[0],
            y=box[1],
            width=box[2] - box[0],
            height=box[3] - box[1],
            fmt=fmt,
            data=data,
        )

    async def refresh(self) -> None:
        self._mark_full()

    def set_quality(self, jpeg_quality: int) -> None:
        self.options.jpeg_quality = max(30, min(90, int(jpeg_quality)))

    def is_closed(self) -> bool:
        return self._closed

    # -- input ------------------------------------------------------------- #

    def _clamp_xy(self, x: int, y: int) -> tuple[int, int]:
        return max(0, min(self.width - 1, int(x))), max(0, min(self.height - 1, int(y)))

    async def pointer(
        self,
        action: str,
        x: int,
        y: int,
        button: str = "left",
        delta: int = 0,
    ) -> None:
        if self._closed or self._conn is None:
            return
        from aardwolf.commons.queuedata.constants import MOUSEBUTTON

        x, y = self._clamp_xy(x, y)
        try:
            if action == "move":
                await self._conn.send_mouse(MOUSEBUTTON.MOUSEBUTTON_HOVER, x, y, False)
            elif action in ("down", "up"):
                mapping = {
                    "left": MOUSEBUTTON.MOUSEBUTTON_LEFT,
                    "right": MOUSEBUTTON.MOUSEBUTTON_RIGHT,
                    "middle": MOUSEBUTTON.MOUSEBUTTON_MIDDLE,
                }
                target = mapping.get(button, MOUSEBUTTON.MOUSEBUTTON_LEFT)
                await self._conn.send_mouse(target, x, y, action == "down")
            elif action == "wheel":
                target = (
                    MOUSEBUTTON.MOUSEBUTTON_WHEEL_UP
                    if delta < 0
                    else MOUSEBUTTON.MOUSEBUTTON_WHEEL_DOWN
                )
                await self._conn.send_mouse(target, x, y, False, steps=120)
        except Exception:
            logger.debug("LunaConn pointer event failed", exc_info=True)

    async def key(self, code: str, down: bool) -> None:
        if self._closed or self._conn is None:
            return
        mapping = KEYMAP.get(code)
        if mapping is None:
            return
        scancode, extended = mapping
        try:
            await self._conn.send_key_scancode(scancode, down, extended)
        except Exception:
            logger.debug("LunaConn key event failed", exc_info=True)

    async def text(self, value: str) -> None:
        if self._closed or self._conn is None:
            return
        for char in value[:4096]:
            try:
                if char in ("\r", "\n"):
                    await self._conn.send_key_scancode(0x1C, True, False)
                    await self._conn.send_key_scancode(0x1C, False, False)
                elif char == "\t":
                    await self._conn.send_key_scancode(0x0F, True, False)
                    await self._conn.send_key_scancode(0x0F, False, False)
                else:
                    await self._conn.send_key_char(ord(char), True)
                    await self._conn.send_key_char(ord(char), False)
            except Exception:
                logger.debug("LunaConn text event failed", exc_info=True)
                return

    async def ctrl_alt_del(self) -> None:
        if self._closed or self._conn is None:
            return
        sequence = ((0x1D, False), (0x38, False), (0x53, True))
        try:
            for scancode, extended in sequence:
                await self._conn.send_key_scancode(scancode, True, extended)
            for scancode, extended in reversed(sequence):
                await self._conn.send_key_scancode(scancode, False, extended)
        except Exception:
            logger.debug("LunaConn Ctrl+Alt+Del failed", exc_info=True)

    # -- teardown ---------------------------------------------------------- #

    async def close(self) -> None:
        if self._closed and self._conn is None and self._reader_task is None:
            return
        self._closed = True
        self._dirty_evt.set()
        task = self._reader_task
        self._reader_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.gather(task, return_exceptions=True)
            except Exception:
                pass
        connection = self._conn
        self._conn = None
        if connection is not None:
            try:
                await asyncio.wait_for(connection.terminate(), timeout=5)
            except BaseException:
                pass
        tunnel = self._tunnel
        self._tunnel = None
        if tunnel is not None:
            try:
                await tunnel.close()
            except BaseException:
                pass


async def open_session(server: Any, options: SessionOptions | None = None) -> LunaConnSession:
    """Open the single LunaConn session for a server row."""
    opts = options or options_for_server(server)
    if getattr(server, "kind", "windows") == "mock":
        demo = DemoDesktopSession(getattr(server, "name", "demo"), opts)
        await demo.start()
        return demo
    session = RDPDesktopSession(server, opts)
    await session.start()
    return session


async def test_connection(server: Any) -> LunaConnTest:
    if getattr(server, "kind", "windows") == "mock":
        return LunaConnTest(True, "演示实例：内置 LunaConn 桌面可用", 0)

    if not vault.unlocked():
        return LunaConnTest(False, "凭据库已锁定，请先用主密码解锁凭据库")

    options = options_for_server(server)
    session = RDPDesktopSession(server, options)
    started = time.monotonic()
    try:
        await session.start()
        elapsed = int((time.monotonic() - started) * 1000)
        return LunaConnTest(
            True,
            f"LunaConn 连接成功（{session.security or 'rdp'}，{session.width}×{session.height}）",
            elapsed,
            {"security": session.security, "width": session.width, "height": session.height},
        )
    except LunaConnError as exc:
        return LunaConnTest(False, str(exc))
    except Exception as exc:  # noqa: BLE001 - surface a sanitised message
        logger.info(
            "LunaConn test failed for server %s: %s",
            getattr(server, "id", "?"),
            type(exc).__name__,
        )
        return LunaConnTest(False, format_rdp_error(exc))
    finally:
        await session.close()
