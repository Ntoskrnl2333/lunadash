"""Dedicated connector contract.

lunadash v2 ships exactly one connector (WebRDP). The old SSH/WinRM/Docker
implementations were removed; new protocols must be added as explicit,
purpose-built connectors and registered in :mod:`app.connectors`.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Protocol


class ConnectorError(Exception):
    """A server row is missing data required to open a connection.

    This error is safe to show to the operator: callers should not include
    credentials or tracebacks in the message.
    """


@dataclass(slots=True)
class SessionOptions:
    """Per-connection rendering/transport preferences."""

    width: int = 1280
    height: int = 800
    jpeg_quality: int = 72
    target_fps: int = 12
    ignore_cert: bool = True


@dataclass(slots=True)
class Frame:
    """One dirty rectangle in encoded form, ready for the WebSocket."""

    x: int
    y: int
    width: int
    height: int
    fmt: int  # 1 = JPEG, 2 = PNG
    data: bytes

    @property
    def payload_size(self) -> int:
        return len(self.data)


@dataclass(slots=True)
class ConnectorTest:
    ok: bool
    detail: str
    latency_ms: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class Session(Protocol):
    """A live remote-desktop session owned by a connector."""

    width: int
    height: int
    mode: str  # "rdp" | "demo"
    security: str  # "nla" | "tls" | "rdp" | "demo" | ""

    async def next_frame(self, timeout: float) -> Frame | None:
        """Wait for the next coalesced dirty region; ``None`` on timeout."""

    async def pointer(
        self,
        action: str,
        x: int,
        y: int,
        button: str = "left",
        delta: int = 0,
    ) -> None:
        """Apply a mouse move/click/wheel event."""

    async def key(self, code: str, down: bool) -> None:
        """Apply a physical key event identified by KeyboardEvent.code."""

    async def text(self, value: str) -> None:
        """Type a Unicode string (IME / mobile / paste)."""

    async def ctrl_alt_del(self) -> None:
        """Send the secure attention sequence."""

    async def refresh(self) -> None:
        """Request that the next frame repaint the whole desktop."""

    def set_quality(self, jpeg_quality: int) -> None:
        """Update the JPEG quality used for larger dirty regions."""

    def is_closed(self) -> bool:
        """True once the upstream session has ended or been closed."""

    async def close(self) -> None:
        """Terminate the upstream session and release resources."""


class Connector(ABC):
    """Base class for a dedicated, single-protocol connector."""

    name: str = ""

    @abstractmethod
    async def open(self, server: Any, options: SessionOptions) -> Session:
        """Open a live session for a ``Server`` row."""

    @abstractmethod
    async def test(self, server: Any) -> ConnectorTest:
        """Validate connectivity/credentials without keeping a session."""
