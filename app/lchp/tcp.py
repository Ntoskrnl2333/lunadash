"""TCP carrier for LCHP.

The link exposes the same async ``send_frame`` / ``recv_frame`` surface as the
reliable UDP link, so the handshake and mux never know which carrier is active.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from .protocol import Frame, ProtocolError, TcpFrameDecoder, encode_tcp_frame

logger = logging.getLogger(__name__)

# Bound the per-link inbox so a peer that floods frames while the handshake is
# still in progress cannot retain unbounded memory.
FRAME_QUEUE_MAX = 512


class LinkClosed(ConnectionError):
    pass


class TcpLink:
    transport_name = "tcp"

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self._decoder = TcpFrameDecoder()
        self._inbox: asyncio.Queue[Frame | None] = asyncio.Queue(maxsize=FRAME_QUEUE_MAX)
        self._send_lock = asyncio.Lock()
        self._closed = False
        self._reader_task = asyncio.create_task(self._read_loop(), name="lchp-tcp-reader")
        peer = writer.get_extra_info("peername")
        self.remote = f"{peer[0]}:{peer[1]}" if peer else "tcp"

    @property
    def closed(self) -> bool:
        return self._closed

    async def _read_loop(self) -> None:
        try:
            while not self._closed:
                chunk = await self.reader.read(65536)
                if not chunk:
                    break
                for frame in self._decoder.feed(chunk):
                    try:
                        self._inbox.put_nowait(frame)
                    except asyncio.QueueFull:
                        raise ProtocolError("receive queue overflow")
        except (asyncio.CancelledError, ProtocolError):
            if not self._closed:
                logger.info("LCHP TCP link %s dropped: protocol error", self.remote)
        except Exception:
            logger.debug("LCHP TCP reader failed", exc_info=True)
        finally:
            self._closed = True
            await self._inbox.put(None)

    async def send_frame(self, frame_type: int, payload: bytes = b"", flags: int = 0) -> None:
        if self._closed:
            raise LinkClosed("TCP link is closed")
        data = encode_tcp_frame(Frame(frame_type, payload, flags))
        async with self._send_lock:
            if self._closed:
                raise LinkClosed("TCP link is closed")
            self.writer.write(data)
            await self.writer.drain()

    async def recv_frame(self, timeout: float | None = None) -> Frame:
        try:
            item = await asyncio.wait_for(self._inbox.get(), timeout) if timeout else await self._inbox.get()
        except asyncio.TimeoutError as exc:
            raise asyncio.TimeoutError from exc
        if item is None:
            raise LinkClosed("TCP link closed by peer")
        return item

    async def close(self) -> None:
        self._closed = True
        task = self._reader_task
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        with contextlib.suppress(Exception):
            self.writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.writer.wait_closed(), timeout=1.0)


class TcpListener:
    transport_name = "tcp"

    def __init__(self, server: asyncio.AbstractServer) -> None:
        self._server = server
        self.port = int(server.sockets[0].getsockname()[1]) if server.sockets else 0

    async def close(self) -> None:
        self._server.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._server.wait_closed(), timeout=1.0)


async def open_tcp_link(host: str, port: int, timeout: float = 8.0) -> TcpLink:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    return TcpLink(reader, writer)


async def listen_tcp(
    host: str,
    port: int,
    on_link: Any,
) -> TcpListener:
    """Start an asyncio TCP server; ``on_link`` is an async callback(TcpLink)."""

    async def _accepted(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        link = TcpLink(reader, writer)
        try:
            await on_link(link)
        except Exception:
            logger.debug("LCHP TCP inbound handler failed", exc_info=True)
            await link.close()

    server = await asyncio.start_server(_accepted, host, port)
    return TcpListener(server)
