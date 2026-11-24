"""Dedicated connector registry.

lunadash v2 supports exactly one connector: WebRDP. There is deliberately no
SSH/WinRM/Docker/TCP fallback. Adding a protocol means adding a purpose-built
connector module and registering it here.
"""
from __future__ import annotations

from typing import Any

from .base import (
    Connector,
    ConnectorError,
    ConnectorTest,
    Frame,
    Session,
    SessionOptions,
)
from .webrdp import WebRDPConnector

DEFAULT_CONNECTOR = "webrdp"

CONNECTORS: dict[str, Connector] = {
    "webrdp": WebRDPConnector(),
}


def get_connector(name: str | None = None) -> Connector:
    """Return a registered connector, or raise for old/unknown protocol names."""
    key = (name or DEFAULT_CONNECTOR).strip().lower()
    connector = CONNECTORS.get(key)
    if connector is None:
        raise ConnectorError(f"不支持的连接器：{key}（仅支持 webrdp）")
    return connector


def connector_for(server: Any) -> Connector:
    return get_connector(getattr(server, "connector", DEFAULT_CONNECTOR))


async def open_session(server: Any, options: SessionOptions | None = None) -> Session:
    from .webrdp import options_for_server

    return await connector_for(server).open(server, options or options_for_server(server))


async def test_connection(server: Any) -> ConnectorTest:
    return await connector_for(server).test(server)


__all__ = [
    "CONNECTORS",
    "DEFAULT_CONNECTOR",
    "Connector",
    "ConnectorError",
    "ConnectorTest",
    "Frame",
    "Session",
    "SessionOptions",
    "get_connector",
    "connector_for",
    "open_session",
    "test_connection",
]
