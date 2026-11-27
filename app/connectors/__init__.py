"""LunaConn: the panel's single, built-in remote-desktop session.

There is no connector registry or connector selection any more. A server either
opens a real RDP session through :mod:`app.connectors.lunaconn` or, for
``kind=mock`` rows, the built-in LunaConn demo session.
"""
from __future__ import annotations

from .lunaconn import (
    clamp_dimensions,
    format_rdp_error,
    open_session,
    options_for_server,
    test_connection,
)
from .types import (
    Frame,
    LunaConnError,
    LunaConnSession,
    LunaConnTest,
    SessionOptions,
)

__all__ = [
    "Frame",
    "LunaConnError",
    "LunaConnSession",
    "LunaConnTest",
    "SessionOptions",
    "clamp_dimensions",
    "format_rdp_error",
    "open_session",
    "options_for_server",
    "test_connection",
]
