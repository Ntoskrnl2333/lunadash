"""LCHP v1: LunaConn hybrid protocol.

Public entry points used by the panel runtime and the standalone agent.
"""

from .crc32c import crc32c
from .protocol import DEFAULT_PORT, Frame, ProtocolError
from .services import (
    FileService,
    build_default_services,
    file_rpc,
    read_status_lines,
    sample_status,
)
from .session import LocalIdentity, PeerConfig, PeerConnection, PeerError, Stream, StreamError
from .supervisor import PeerSupervisor

__all__ = [
    "DEFAULT_PORT",
    "FileService",
    "Frame",
    "LocalIdentity",
    "PeerConfig",
    "PeerConnection",
    "PeerError",
    "PeerSupervisor",
    "ProtocolError",
    "Stream",
    "StreamError",
    "build_default_services",
    "crc32c",
    "file_rpc",
    "read_status_lines",
    "sample_status",
]
