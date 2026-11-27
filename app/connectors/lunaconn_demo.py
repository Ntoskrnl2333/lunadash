"""Built-in LunaConn demo desktop.

``kind=mock`` instances are not a second remote protocol: they are driven by the
same LunaConn session contract and binary frame protocol as a real RDP host.
That keeps the UI and the e2e tests useful when no Windows VM is available.
"""
from __future__ import annotations

import asyncio
import io
import math
from datetime import datetime
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from .types import Frame, SessionOptions


def _clamp_dimensions(width: int, height: int) -> tuple[int, int]:
    w = max(640, min(1920, int(width or 1280)))
    h = max(480, min(1200, int(height or 800)))
    return w - w % 4, h - h % 4

_W, _H = 1024, 640
_TASKBAR_H = 44
_BG_TOP = (18, 32, 54)
_BG_BOTTOM = (8, 14, 24)
_ACCENT = (84, 160, 255)
_GREEN = (74, 222, 128)
_TEXT = (229, 236, 246)
_MUTED = (137, 151, 172)
_CARD = (24, 32, 44)
_CARD_2 = (30, 40, 55)

_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


@lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _rounded(draw: ImageDraw.ImageDraw, box, radius: int, fill, outline=None, width: int = 1):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        current = ""
        for char in paragraph:
            trial = current + char
            if draw.textlength(trial, font=font) <= max_width:
                current = trial
            else:
                if current:
                    lines.append(current)
                current = char
        lines.append(current)
    return lines


class DemoDesktopSession:
    """A small interactive fake Windows desktop used by ``kind=mock`` rows."""

    mode = "demo"
    security = "demo"

    def __init__(self, server_name: str, options: SessionOptions) -> None:
        self.server_name = server_name or "demo"
        self.options = options
        self.width, self.height = _clamp_dimensions(
            max(800, options.width), max(600, options.height)
        )
        if (self.width, self.height) == (_W, _H):
            self._w, self._h = _W, _H
        else:
            self._w, self._h = self.width, self.height
        self._wallpaper = self._make_wallpaper()
        self._closed = False
        self._dirty_evt = asyncio.Event()
        self._cursor = [self._w // 2, self._h // 2]
        self._typed = ""
        self._clicks = 0
        self._shift = False
        self._caps = False
        self._message = "移动鼠标、点击按钮、输入文本，验证 LunaConn 输入/帧链路。"
        self._button_hover = False
        self._render()

    # -- static background -------------------------------------------------- #

    def _make_wallpaper(self) -> Image.Image:
        img = Image.new("RGB", (self._w, self._h), _BG_TOP)
        draw = ImageDraw.Draw(img)
        for y in range(self._h):
            t = y / max(1, self._h - 1)
            color = tuple(
                int(_BG_TOP[i] * (1 - t) + _BG_BOTTOM[i] * t) for i in range(3)
            )
            draw.line([(0, y), (self._w, y)], fill=color)
        # Soft diagonal glow bands, drawn once and reused.
        for offset in (-180, 120, 380):
            points = []
            for y in range(0, self._h, 4):
                points.append((int(self._w * 0.18 + offset + math.sin(y / 90) * 80), y))
            for i in range(len(points) - 1):
                draw.line([points[i], points[i + 1]], fill=(40, 81, 140), width=2)
        return img

    # -- rendering ---------------------------------------------------------- #

    def _render(self) -> Image.Image:
        image = self._wallpaper.copy()
        draw = ImageDraw.Draw(image)
        now = datetime.now()
        title_font = _font(24)
        body_font = _font(15)
        small_font = _font(12)
        mono_font = _font(14)

        # A fake application window.
        wx, wy, ww, wh = 120, 82, self._w - 240, self._h - 190
        _rounded(draw, (wx + 6, wy + 8, wx + ww + 6, wy + wh + 8), 18, (4, 8, 16))
        _rounded(draw, (wx, wy, wx + ww, wy + wh), 18, _CARD, (56, 70, 92), 1)
        _rounded(draw, (wx, wy, wx + ww, wy + 46), 18, _CARD_2)
        draw.rectangle((wx, wy + 28, wx + ww, wy + 46), fill=_CARD_2)
        draw.ellipse((wx + 18, wy + 15, wx + 30, wy + 27), fill=(248, 113, 113))
        draw.ellipse((wx + 36, wy + 15, wx + 48, wy + 27), fill=(250, 204, 21))
        draw.ellipse((wx + 54, wy + 15, wx + 66, wy + 27), fill=(74, 222, 128))
        draw.text((wx + 84, wy + 13), "LunaConn 演示桌面", font=body_font, fill=_TEXT)

        draw.text((wx + 28, wy + 72), "LunaConn session · demo mode", font=small_font, fill=_ACCENT)
        draw.text((wx + 28, wy + 98), "此实例没有连接真实主机，但帧流与输入协议和真实 RDP 完全一致。",
                  font=body_font, fill=_TEXT)
        draw.text((wx + 28, wy + 128), "这个窗口会回显你的鼠标位置、点击和键盘输入。",
                  font=body_font, fill=_MUTED)

        # Status tiles.
        tile_y = wy + 166
        tiles = [
            ("会话模式", "DEMO", _ACCENT),
            ("鼠标位置", f"{self._cursor[0]}, {self._cursor[1]}", _GREEN),
            ("点击次数", str(self._clicks), (250, 204, 21)),
        ]
        tile_w = (ww - 56 - 24) // 3
        for index, (label, value, color) in enumerate(tiles):
            tx = wx + 28 + index * (tile_w + 12)
            _rounded(draw, (tx, tile_y, tx + tile_w, tile_y + 64), 10, (18, 25, 36), (44, 57, 76), 1)
            draw.text((tx + 12, tile_y + 10), label, font=small_font, fill=_MUTED)
            draw.text((tx + 12, tile_y + 32), value, font=body_font, fill=color)

        # Text output box.
        box_y = tile_y + 82
        _rounded(draw, (wx + 28, box_y, wx + ww - 28, box_y + 74), 10, (14, 20, 30), (44, 57, 76), 1)
        draw.text((wx + 42, box_y + 10), "键盘输入回显", font=small_font, fill=_MUTED)
        echo = self._typed[-90:] if self._typed else "（点击画布后直接输入）"
        draw.text((wx + 42, box_y + 30), echo, font=mono_font, fill=_TEXT)

        # A button that exercises mouse clicks.
        btn = (wx + 28, box_y + 92, wx + 196, box_y + 134)
        self._button_box = btn
        hover = btn[0] <= self._cursor[0] <= btn[2] and btn[1] <= self._cursor[1] <= btn[3]
        self._button_hover = hover
        _rounded(draw, btn, 8, (46, 106, 190) if hover else (38, 86, 155))
        draw.text((btn[0] + 18, btn[1] + 9), "点击测试按钮", font=body_font, fill=_TEXT)

        draw.text((wx + 220, box_y + 98), self._message, font=small_font, fill=_MUTED)
        draw.text((wx + 28, wy + wh - 34),
                  f"draw calls are coalesced into dirty rectangles · {self._w}×{self._h} · "
                  f"{now:%Y-%m-%d %H:%M:%S}",
                  font=small_font, fill=(96, 113, 138))

        # Taskbar.
        _rounded(draw, (0, self._h - _TASKBAR_H, self._w, self._h), 0, (10, 16, 25))
        draw.rectangle((0, self._h - _TASKBAR_H, self._w, self._h - _TASKBAR_H + 1), fill=(38, 52, 72))
        _rounded(draw, (10, self._h - _TASKBAR_H + 7, 42, self._h - 7), 8, (28, 42, 62))
        for dx, dy in ((3, 3), (17, 3), (3, 17), (17, 17)):
            draw.rectangle((16 + dx, self._h - 30 + dy, 22 + dx, self._h - 24 + dy), fill=_ACCENT)
        draw.text((54, self._h - 32), "开始", font=small_font, fill=_TEXT)
        draw.text((104, self._h - 32), "LunaConn 演示", font=small_font, fill=_MUTED)
        # Clock region.
        clock = now.strftime("%H:%M:%S")
        cw = draw.textlength(clock, font=small_font)
        draw.text((self._w - cw - 16, self._h - 32), clock, font=small_font, fill=_TEXT)
        draw.text((self._w - 110, self._h - 32), now.strftime("%m-%d"), font=small_font, fill=_MUTED)

        # Local cursor arrow.
        cx, cy = self._cursor
        arrow = [(cx, cy), (cx, cy + 18), (cx + 5, cy + 13), (cx + 12, cy + 20), (cx + 16, cy + 16),
                 (cx + 9, cy + 9), (cx + 15, cy + 8)]
        draw.polygon(arrow, fill=(248, 250, 252), outline=(8, 12, 20))
        return image

    def _mark(self) -> None:
        self._dirty_evt.set()

    # -- session protocol --------------------------------------------------- #

    async def start(self) -> None:
        self._mark()

    async def next_frame(self, timeout: float) -> Frame | None:
        try:
            await asyncio.wait_for(self._dirty_evt.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        self._dirty_evt.clear()
        image = self._render()
        fmt, data = await asyncio.to_thread(self._encode, image)
        return Frame(x=0, y=0, width=self._w, height=self._h, fmt=fmt, data=data)

    @staticmethod
    def _encode(image: Image.Image) -> tuple[int, bytes]:
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=82, optimize=False)
        return 1, out.getvalue()

    async def refresh(self) -> None:
        self._mark()

    def set_quality(self, jpeg_quality: int) -> None:
        # The demo always uses a fixed, readable quality.
        return

    def is_closed(self) -> bool:
        return self._closed

    async def pointer(
        self,
        action: str,
        x: int,
        y: int,
        button: str = "left",
        delta: int = 0,
    ) -> None:
        if self._closed:
            return
        self._cursor = [max(0, min(self._w - 1, int(x))), max(0, min(self._h - 1, int(y)))]
        if action == "down" and button == "left":
            box = getattr(self, "_button_box", (148, 422, 316, 464))
            if box[0] <= self._cursor[0] <= box[2] and box[1] <= self._cursor[1] <= box[3]:
                self._clicks += 1
                self._message = f"按钮点击成功（第 {self._clicks} 次），输入链路正常。"
            else:
                self._message = f"左键点击：({self._cursor[0]}, {self._cursor[1]})"
        elif action == "wheel":
            self._message = "滚轮事件已收到" if delta else "滚轮事件已收到"
        self._mark()

    async def key(self, code: str, down: bool) -> None:
        if self._closed:
            return
        if code in ("ShiftLeft", "ShiftRight"):
            self._shift = down
            return
        if code == "CapsLock":
            if down:
                self._caps = not self._caps
            return
        if code in ("ControlLeft", "ControlRight", "AltLeft", "AltRight", "MetaLeft", "MetaRight"):
            return
        if down:
            chars = {
                "Space": " ",
                "Comma": ",",
                "Period": ".",
                "Slash": "/",
                "Semicolon": ";",
                "Quote": "'",
                "Minus": "-",
                "Equal": "=",
                "Backslash": "\\",
                "Backquote": "`",
                "BracketLeft": "[",
                "BracketRight": "]",
                "NumpadAdd": "+",
                "NumpadSubtract": "-",
                "NumpadMultiply": "*",
                "NumpadDivide": "/",
                "NumpadDecimal": ".",
                "Enter": "\n",
                "Tab": "\t",
            }
            if code.startswith("Key") and len(code) == 4:
                char = code[3].lower()
                if self._shift ^ self._caps:
                    char = char.upper()
                self._typed = (self._typed + char)[-240:]
            elif code.startswith("Digit") and len(code) == 6:
                self._typed = (self._typed + code[5])[-240:]
            elif code in chars:
                self._typed = (self._typed + chars[code])[-240:]
            elif code == "Backspace":
                self._typed = self._typed[:-1]
            elif code == "Escape":
                self._message = "演示桌面不会关闭；请使用工具栏关闭会话。"
            self._message = "键盘输入已收到，回显在输入框。"
            self._mark()

    async def text(self, value: str) -> None:
        if self._closed:
            return
        self._typed = (self._typed + value)[-240:]
        self._message = "键盘/文本输入已收到，回显在上方输入框。"
        self._mark()

    async def ctrl_alt_del(self) -> None:
        self._message = "Ctrl+Alt+Del 已发送到演示会话。"
        self._mark()

    async def close(self) -> None:
        self._closed = True
        self._dirty_evt.set()
