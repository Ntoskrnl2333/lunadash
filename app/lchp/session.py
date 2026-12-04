"""LCHP handshake, multiplexed streams and the symmetric peer connection."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .crypto import (
    FrameCipher,
    auth_proof,
    derive_keys,
    handshake_transcript,
    make_nonce,
    session_id as derive_session_id,
    verify_proof,
)
from .protocol import (
    AUTH,
    DATA,
    DUPLICATE,
    FIN,
    GOAWAY,
    HELLO,
    OPEN,
    OPEN_ACK,
    OPEN_ERR,
    PING,
    PONG,
    READY,
    REJECT,
    RST,
    WINDOW,
    Frame,
    ProtocolError,
    json_bytes,
    parse_stream_payload,
    parse_window_payload,
    stream_payload,
    window_payload,
)

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
DEFAULT_WINDOW = 256 * 1024
STREAM_LIMIT = 256
MAX_STREAM_WINDOW = 4 * DEFAULT_WINDOW
MAX_DATA_CHUNK = 32 * 1024
MAX_UDP_DATA_CHUNK = 1024
HEARTBEAT = 5.0
HANDSHAKE_TIMEOUT = 8.0


class PeerError(Exception):
    """A peer could not be authenticated or the connection failed."""


class StreamError(Exception):
    pass


@dataclass(slots=True)
class PeerConfig:
    node_id: str
    name: str = ""
    endpoints: list[str] = field(default_factory=list)
    transports: list[str] = field(default_factory=lambda: ["udp", "tcp"])
    psk: bytes = b""
    services: list[str] = field(default_factory=lambda: ["status", "rdp", "ssh", "file"])
    retry_interval: float = 10.0
    connect_timeout: float = 8.0
    keepalive: float = HEARTBEAT
    enabled: bool = True
    # False when this node cannot reach the peer (NAT / no public IP); the
    # supervisor then only accepts inbound connections from that peer.
    dial: bool = True
    server_id: int | None = None
    # Runtime state maintained by the supervisor.
    state: str = "idle"
    last_error: str = ""
    last_attempt: float | None = None
    next_attempt: float | None = None
    connected_at: float | None = None
    transport: str = ""

    def endpoint(self) -> tuple[str, int] | None:
        if not self.endpoints:
            return None
        value = self.endpoints[0]
        if value.startswith("["):
            host, _, rest = value[1:].partition("]")
            port = rest.lstrip(":")
        else:
            host, _, port = value.rpartition(":")
        try:
            return host, int(port or DEFAULT_PORT)
        except ValueError:
            return None


@dataclass(slots=True)
class LocalIdentity:
    node_id: str
    name: str
    role: str = "dash"
    services: list[str] = field(default_factory=lambda: ["status", "rdp", "ssh", "file"])
    port: int = 17890


class PeerConnection:
    """An authenticated LCHP connection with multiplexed streams."""

    def __init__(
        self,
        link: Any,
        local: LocalIdentity,
        peer: PeerConfig,
        hello_local: dict[str, Any],
        hello_remote: dict[str, Any],
        session: str,
        send_cipher: FrameCipher,
        recv_cipher: FrameCipher,
    ) -> None:
        self.link = link
        self.local = local
        self.peer = peer
        self.hello_local = hello_local
        self.hello_remote = hello_remote
        self.session_id = session
        self.connection_key = ""
        self.transport = getattr(link, "transport_name", "tcp")
        self.send_cipher = send_cipher
        self.recv_cipher = recv_cipher
        self.created_at = time.time()
        self.last_recv = time.monotonic()
        self.last_ping = 0.0
        self._ping_sent = 0.0
        self.rtt_ms: float | None = None
        self.bytes_in = 0
        self.bytes_out = 0
        self.closed = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._stream_limit = STREAM_LIMIT
        self._streams: dict[int, Stream] = {}
        self._next_stream = 0
        self._stream_bit = 0 if local.node_id < peer.node_id else 1
        self._services: dict[str, ServiceHandler] = {}
        self._run_task: asyncio.Task | None = None
        self._close_reason = ""
        self._retired = False
        self._stats_lock = asyncio.Lock()

    # -- construction ------------------------------------------------------- #

    @classmethod
    async def handshake(
        cls,
        link: Any,
        local: LocalIdentity,
        peer: PeerConfig | None = None,
        resolve_peer: Callable[[dict[str, Any]], PeerConfig | None] | None = None,
        timeout: float = HANDSHAKE_TIMEOUT,
        dialer: bool = False,
    ) -> "PeerConnection":
        hello_local = {
            "version": PROTOCOL_VERSION,
            "node_id": local.node_id,
            "name": local.name,
            "role": local.role,
            "nonce": make_nonce(),
            "transport": getattr(link, "transport_name", "tcp"),
            "dialer": bool(dialer),
            "ts": int(time.time()),
            "services": list(local.services),
        }
        await link.send_frame(HELLO, json_bytes(hello_local))
        remote = await link.recv_frame(timeout=timeout)
        if remote.type != HELLO:
            await _reject(link, 400, "expected HELLO")
            raise PeerError("peer did not start with HELLO")
        hello_remote = remote.json()
        if not isinstance(hello_remote, dict):
            await _reject(link, 400, "bad HELLO")
            raise PeerError("bad HELLO")
        if int(hello_remote.get("version", 0) or 0) != PROTOCOL_VERSION:
            await _reject(link, 426, "version mismatch")
            raise PeerError("peer protocol version mismatch")
        remote_node = str(hello_remote.get("node_id", ""))
        if not remote_node or remote_node == local.node_id:
            await _reject(link, 400, "bad node id")
            raise PeerError("peer node id is invalid")
        if peer is None and resolve_peer is not None:
            peer = resolve_peer(hello_remote)
        if peer is None:
            await _reject(link, 403, "unknown peer")
            raise PeerError("unknown peer")
        if peer.node_id != remote_node:
            await _reject(link, 403, "peer identity mismatch")
            raise PeerError("peer identity mismatch")
        if not peer.psk:
            await _reject(link, 403, "peer has no PSK")
            raise PeerError("peer has no PSK")

        transcript = handshake_transcript(hello_local, hello_remote)
        proof = auth_proof(peer.psk, transcript, local.node_id)
        await link.send_frame(
            AUTH, json_bytes({"node_id": local.node_id, "proof": proof.hex()})
        )
        auth_frame = await link.recv_frame(timeout=timeout)
        if auth_frame.type != AUTH:
            await _reject(link, 401, "authentication required")
            raise PeerError("peer did not authenticate")
        auth = auth_frame.json()
        try:
            remote_proof = bytes.fromhex(str(auth.get("proof", "")))
        except ValueError as exc:
            await _reject(link, 401, "bad proof")
            raise PeerError("peer sent a malformed proof") from exc
        if str(auth.get("node_id", "")) != remote_node or not verify_proof(
            peer.psk, transcript, remote_node, remote_proof
        ):
            await _reject(link, 401, "authentication failed")
            raise PeerError("peer authentication failed")

        sid = derive_session_id(transcript, hello_local, hello_remote)
        ready = {
            "session_id": sid,
            "version": PROTOCOL_VERSION,
            "stream_limit": STREAM_LIMIT,
            "window": DEFAULT_WINDOW,
            "heartbeat": peer.keepalive,
            "services": list(local.services),
        }
        await link.send_frame(READY, json_bytes(ready))
        remote_ready_frame = await link.recv_frame(timeout=timeout)
        if remote_ready_frame.type == REJECT:
            raise PeerError(_reject_reason(remote_ready_frame))
        if remote_ready_frame.type != READY:
            await _reject(link, 400, "expected READY")
            raise PeerError("peer did not finish handshake")
        remote_ready = remote_ready_frame.json()
        if str(remote_ready.get("session_id", "")) != sid:
            await _reject(link, 400, "session mismatch")
            raise PeerError("handshake session mismatch")

        keys = derive_keys(peer.psk, transcript)
        if local.node_id < peer.node_id:
            send_key, recv_key, send_dir, recv_dir = keys.a_to_b, keys.b_to_a, 0, 1
        else:
            send_key, recv_key, send_dir, recv_dir = keys.b_to_a, keys.a_to_b, 1, 0
        peer.name = str(hello_remote.get("name") or peer.name)
        peer.transport = getattr(link, "transport_name", "tcp")
        dialer_node = local.node_id if dialer else remote_node
        nonces = "|".join(sorted(str(h.get("nonce", "")) for h in (hello_local, hello_remote)))
        connection_key = f"{dialer_node}:{nonces}"
        conn = cls(
            link,
            local,
            peer,
            hello_local,
            hello_remote,
            sid,
            FrameCipher(send_key, send_dir),
            FrameCipher(recv_key, recv_dir),
        )
        conn.connection_key = connection_key
        return conn

    def start(self) -> None:
        if self._run_task is None:
            self._run_task = asyncio.create_task(self._run(), name="lchp-connection")

    def register_service(self, name: str, handler: "ServiceHandler") -> None:
        self._services[name] = handler

    # -- mux API ------------------------------------------------------------ #

    async def send_frame(self, frame_type: int, payload: bytes = b"", flags: int = 0) -> None:
        if self.closed.is_set():
            raise ConnectionError("LCHP connection is closed")
        sealed = self.send_cipher.seal(frame_type, payload)
        async with self._send_lock:
            await self.link.send_frame(frame_type, sealed, flags)
            self.bytes_out += len(sealed)

    async def open_stream(
        self,
        service: str,
        metadata: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> "Stream":
        if self.closed.is_set():
            raise ConnectionError("LCHP connection is closed")
        self._next_stream = (self._next_stream + 1) & 0x7FFFFFFF
        sid = (self._stream_bit << 31) | self._next_stream
        stream = Stream(self, sid, service, 0)
        self._streams[sid] = stream
        payload = json_bytes(
            {
                "stream_id": sid,
                "service": service,
                "window": DEFAULT_WINDOW,
                "metadata": metadata or {},
            }
        )
        try:
            await self.send_frame(OPEN, payload)
            await asyncio.wait_for(stream._opened, timeout=timeout)
            return stream
        except Exception:
            self._streams.pop(sid, None)
            stream._abort("open failed")
            raise

    async def close(self, reason: str = "local_close") -> None:
        if self.closed.is_set():
            return
        self._close_reason = reason
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                self.send_frame(GOAWAY, json_bytes({"reason": reason})), timeout=1.5
            )
        self.closed.set()
        for stream in list(self._streams.values()):
            stream._abort(reason)
        self._streams.clear()
        task = self._run_task
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.link.close(), timeout=2.0)

    # -- receive loop ------------------------------------------------------- #

    async def _run(self) -> None:
        keepalive = max(5.0, float(self.peer.keepalive or HEARTBEAT))
        try:
            self._ping_sent = time.monotonic()
            await self.send_frame(PING, b"")
            while not self.closed.is_set():
                try:
                    frame = await self.link.recv_frame(timeout=keepalive)
                except asyncio.TimeoutError:
                    now = time.monotonic()
                    if now - self.last_recv > keepalive * 2.5:
                        raise PeerError("heartbeat timeout")
                    # A congested UDP send window must not block the heartbeat
                    # forever; a stalled peer is closed instead.
                    self._ping_sent = time.monotonic()
                    await asyncio.wait_for(self.send_frame(PING, b""), timeout=2.0)
                    continue
                self.last_recv = time.monotonic()
                if frame.type in (HELLO, AUTH, READY, REJECT, DUPLICATE):
                    raise ProtocolError("handshake frame after READY")
                try:
                    payload = self.recv_cipher.open(frame.type, frame.payload)
                except ProtocolError:
                    raise
                self.bytes_in += len(frame.payload)
                await self._dispatch(frame.type, payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("LCHP connection %s ended: %s", self.peer.name or self.peer.node_id, exc)
            self._close_reason = str(exc)
        finally:
            if not self.closed.is_set():
                self.closed.set()
            for stream in list(self._streams.values()):
                stream._abort(self._close_reason or "connection closed")
            self._streams.clear()
            with contextlib.suppress(Exception):
                await self.link.close()

    async def _dispatch(self, frame_type: int, payload: bytes) -> None:
        if frame_type == OPEN:
            await self._handle_open(payload)
        elif frame_type == DATA:
            sid, data = parse_stream_payload(payload)
            stream = self._streams.get(sid)
            if stream is not None:
                stream._feed(data)
        elif frame_type == WINDOW:
            sid, credit = parse_window_payload(payload)
            stream = self._streams.get(sid)
            if stream is not None:
                stream._add_credit(credit)
        elif frame_type == OPEN_ACK:
            data = _json(payload)
            stream = self._streams.get(int(data.get("stream_id", 0)))
            if stream is not None:
                stream._opened_result(True, int(data.get("window", DEFAULT_WINDOW)))
        elif frame_type in (OPEN_ERR, RST):
            data = _json(payload)
            stream = self._streams.get(int(data.get("stream_id", 0)))
            if stream is not None:
                error = str(data.get("error", "stream rejected"))
                if stream._opened.done():
                    stream._abort(error)
                    self._streams.pop(stream.stream_id, None)
                else:
                    stream._opened_result(False, error)
        elif frame_type == FIN:
            sid = _stream_id(payload)
            stream = self._streams.get(sid)
            if stream is not None:
                stream._feed_eof()
        elif frame_type == PING:
            await self.send_frame(PONG, payload)
        elif frame_type == PONG:
            if self._ping_sent:
                self.rtt_ms = (time.monotonic() - self._ping_sent) * 1000.0
                self._ping_sent = 0.0
        elif frame_type == GOAWAY:
            raise PeerError("peer sent GOAWAY")

    async def _handle_open(self, payload: bytes) -> None:
        data = _json(payload)
        sid = int(data.get("stream_id", 0))
        service = str(data.get("service", ""))
        metadata = data.get("metadata") or {}
        try:
            window = int(data.get("window", DEFAULT_WINDOW))
        except (TypeError, ValueError):
            window = DEFAULT_WINDOW
        window = max(1, min(MAX_STREAM_WINDOW, window))
        if sid in self._streams or sid == 0:
            await self._reject_stream(sid, "duplicate stream id")
            return
        if service not in self.peer.services:
            await self._reject_stream(sid, f"service denied for peer: {service}")
            return
        if service not in self._services:
            await self._reject_stream(sid, f"service not allowed: {service}")
            return
        if len(self._streams) >= self._stream_limit:
            await self._reject_stream(sid, "stream limit exceeded")
            return
        stream = Stream(self, sid, service, window)
        stream._opened.set_result(True)
        self._streams[sid] = stream
        await self.send_frame(
            OPEN_ACK, json_bytes({"stream_id": sid, "window": DEFAULT_WINDOW})
        )
        handler = self._services[service]
        task = asyncio.create_task(self._run_handler(handler, stream, metadata), name=f"lchp-{service}")
        stream._handler_task = task

    async def _run_handler(self, handler: "ServiceHandler", stream: "Stream", metadata: dict[str, Any]) -> None:
        try:
            await handler(stream, metadata)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("LCHP service handler failed", exc_info=True)
            with contextlib.suppress(Exception):
                await self._reject_stream(stream.stream_id, "service error")

    async def _reject_stream(self, sid: int, reason: str) -> None:
        with contextlib.suppress(Exception):
            await self.send_frame(OPEN_ERR, json_bytes({"stream_id": sid, "error": reason}))
        stream = self._streams.pop(sid, None)
        if stream is not None:
            stream._abort(reason)

    def _drop_stream(self, sid: int) -> None:
        self._streams.pop(sid, None)
        if self._retired and not self._streams and not self.closed.is_set():
            asyncio.create_task(self.close("retired"))

    def stats(self) -> dict[str, Any]:
        return {
            "node_id": self.peer.node_id,
            "name": self.peer.name,
            "transport": self.transport,
            "session_id": self.session_id,
            "rtt_ms": round(self.rtt_ms, 1) if self.rtt_ms is not None else None,
            "bytes_in": self.bytes_in,
            "bytes_out": self.bytes_out,
            "streams": len(self._streams),
            "connected_at": self.created_at,
        }


class Stream:
    """A byte stream multiplexed over a PeerConnection."""

    def __init__(self, connection: PeerConnection, sid: int, service: str, send_window: int) -> None:
        self.connection = connection
        self.stream_id = sid
        self.service = service
        self._send_credit = max(0, send_window)
        self._send_ready = asyncio.Event()
        self._incoming = bytearray()
        self._recv_event = asyncio.Event()
        self._eof = False
        self._closed = False
        self._fin_sent = False
        self._opened: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._handler_task: asyncio.Task | None = None

    @property
    def closed(self) -> bool:
        return self._closed

    async def read(self, n: int = -1, timeout: float | None = None) -> bytes:
        if n == 0:
            return b""
        deadline = time.monotonic() + timeout if timeout else None
        while not self._incoming and not self._eof and not self._closed:
            self._recv_event.clear()
            if self._incoming or self._eof or self._closed:
                break
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                await asyncio.wait_for(self._recv_event.wait(), remaining)
            else:
                await self._recv_event.wait()
        if not self._incoming:
            return b""
        take = len(self._incoming) if n is None or n < 0 else min(n, len(self._incoming))
        data = bytes(self._incoming[:take])
        del self._incoming[:take]
        if data:
            self.connection._stream_consumed(self.stream_id, len(data))
        return data

    async def read_exact(self, n: int, timeout: float | None = None) -> bytes:
        chunks: list[bytes] = []
        remaining = n
        deadline = time.monotonic() + timeout if timeout else None
        while remaining > 0:
            wait = None if deadline is None else max(0.0, deadline - time.monotonic())
            chunk = await self.read(remaining, timeout=wait)
            if not chunk:
                raise StreamError("stream closed before requested data arrived")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    async def write(self, data: bytes) -> None:
        if self._closed:
            raise StreamError("stream is closed")
        offset = 0
        chunk_size = (
            MAX_UDP_DATA_CHUNK
            if self.connection.transport == "udp"
            else MAX_DATA_CHUNK
        )
        while offset < len(data):
            chunk = data[offset : offset + chunk_size]
            while self._send_credit <= 0:
                self._send_ready.clear()
                if self._send_credit > 0:
                    break
                if self._closed:
                    raise StreamError("stream is closed")
                await self._send_ready.wait()
            take = min(len(chunk), self._send_credit)
            await self.connection.send_frame(DATA, stream_payload(self.stream_id, chunk[:take]))
            self._send_credit -= take
            offset += take

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if not self._fin_sent:
            self._fin_sent = True
            with contextlib.suppress(Exception):
                await self.connection.send_frame(FIN, stream_payload(self.stream_id, b""))
        self.connection._drop_stream(self.stream_id)
        self._send_ready.set()
        self._recv_event.set()
        current = asyncio.current_task()
        if self._handler_task and self._handler_task is not current and not self._handler_task.done():
            self._handler_task.cancel()

    # -- receive-side helpers ----------------------------------------------- #

    def _feed(self, data: bytes) -> None:
        if not data:
            return
        # A sender respects the advertised window; cap defensively.
        if len(self._incoming) + len(data) > 2 * DEFAULT_WINDOW:
            self._abort("receive window overflow")
            return
        self._incoming.extend(data)
        self._recv_event.set()

    def _feed_eof(self) -> None:
        self._eof = True
        self._recv_event.set()

    def _add_credit(self, credit: int) -> None:
        self._send_credit += max(0, credit)
        if self._send_credit > 0:
            self._send_ready.set()

    def _opened_result(self, ok: bool, value: int | str) -> None:
        if self._opened.done():
            return
        if ok:
            self._send_credit = max(0, int(value))
            self._opened.set_result(True)
        else:
            self._opened.set_exception(StreamError(str(value)))

    def _abort(self, reason: str) -> None:
        self._closed = True
        self._eof = True
        if not self._opened.done():
            self._opened.set_exception(StreamError(reason))
        self._recv_event.set()
        self._send_ready.set()


# Called by PeerConnection when stream data is consumed; sends a WINDOW update.
def _stream_consumed(self: PeerConnection, sid: int, amount: int) -> None:
    if amount <= 0 or self.closed.is_set():
        return
    with contextlib.suppress(Exception):
        asyncio.create_task(self.send_frame(WINDOW, window_payload(sid, amount)))


PeerConnection._stream_consumed = _stream_consumed  # type: ignore[attr-defined]


ServiceHandler = Callable[[Stream, dict[str, Any]], Awaitable[None]]


def _json(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("invalid JSON frame") from exc
    if not isinstance(value, dict):
        raise ProtocolError("JSON frame must be an object")
    return value


def _stream_id(payload: bytes) -> int:
    if len(payload) < 4:
        raise ProtocolError("short stream frame")
    return int.from_bytes(payload[:4], "big")


def _reject_reason(frame: Frame) -> str:
    try:
        data = frame.json()
        return f"{data.get('code', '')}: {data.get('reason', 'rejected')}"
    except ProtocolError:
        return "peer rejected the connection"


async def _reject(link: Any, code: int, reason: str) -> None:
    with contextlib.suppress(Exception):
        await link.send_frame(REJECT, json_bytes({"code": code, "reason": reason}))

