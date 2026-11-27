"""Symmetric peer supervisor: accept, dial, deduplicate and retry.

Both LunaDash and the LunaConn agent run this same class. A node is not a
server or a client; it is a peer that happens to listen on the hybrid port and
also retries every configured peer on a configurable interval (10 seconds by
default).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from typing import Any, Awaitable, Callable

from .session import LocalIdentity, PeerConfig, PeerConnection, PeerError, ServiceHandler
from .tcp import TcpLink, TcpListener, listen_tcp, open_tcp_link
from .udp import UdpEndpoint, UdpLink, UdpListener, listen_udp, new_connection_id

logger = logging.getLogger(__name__)


class PeerSupervisor:
    def __init__(
        self,
        local: LocalIdentity,
        host: str = "0.0.0.0",
        port: int = 17890,
        *,
        allow_unknown: bool = False,
    ) -> None:
        self.local = local
        self.host = host
        self.port = port
        self.allow_unknown = allow_unknown
        self.peers: dict[str, PeerConfig] = {}
        self.connections: dict[str, PeerConnection] = {}
        self._dialing: set[str] = set()
        self._tcp_listener: TcpListener | None = None
        self._udp_listener: UdpListener | None = None
        self._udp_endpoint: UdpEndpoint | None = None
        self._tick_task: asyncio.Task | None = None
        self._watch_tasks: set[asyncio.Task] = set()
        self._dial_tasks: set[asyncio.Task] = set()
        self._retired: set[PeerConnection] = set()
        self._lock = asyncio.Lock()
        self._closed = False
        self._started_at = time.time()
        self._service_provider: (
            Callable[[PeerConnection], dict[str, ServiceHandler] | Awaitable[dict[str, ServiceHandler]]]
            | None
        ) = None
        self._connected_hook: Callable[[PeerConnection], Any] | None = None
        self._disconnected_hook: Callable[[PeerConnection], Any] | None = None
        self.last_error = ""

    # -- lifecycle ---------------------------------------------------------- #

    def set_service_provider(self, provider: Callable[..., Any]) -> None:
        self._service_provider = provider

    def on_connected(self, hook: Callable[[PeerConnection], Any]) -> None:
        self._connected_hook = hook

    def on_disconnected(self, hook: Callable[[PeerConnection], Any]) -> None:
        self._disconnected_hook = hook

    async def start(self) -> None:
        if self._tcp_listener is not None:
            return
        self._closed = False
        try:
            self._tcp_listener = await listen_tcp(self.host, self.port, self._on_inbound_tcp)
        except OSError as exc:
            self.last_error = f"TCP 监听失败：{exc}"
            logger.warning("LCHP TCP listen failed on %s:%s: %s", self.host, self.port, exc)
        try:
            self._udp_listener = await listen_udp(self.host, self.port, self._on_inbound_udp)
            self._udp_endpoint = self._udp_listener.endpoint
        except OSError as exc:
            logger.warning("LCHP UDP listen failed on %s:%s: %s", self.host, self.port, exc)
            self._udp_listener = None
        actual = self._tcp_listener.port if self._tcp_listener else self.port
        self.port = actual
        self.local.port = actual
        self._tick_task = asyncio.create_task(self._dial_loop(), name="lchp-supervisor")
        logger.info("LCHP supervisor listening on %s:%s (tcp=%s udp=%s)", self.host, actual, bool(self._tcp_listener), bool(self._udp_listener))

    async def stop(self) -> None:
        self._closed = True
        task = self._tick_task
        self._tick_task = None
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        for task in list(self._dial_tasks):
            task.cancel()
        if self._dial_tasks:
            with contextlib.suppress(BaseException):
                await asyncio.gather(*list(self._dial_tasks), return_exceptions=True)
        for task in list(self._watch_tasks):
            task.cancel()
        if self._watch_tasks:
            with contextlib.suppress(BaseException):
                await asyncio.gather(*list(self._watch_tasks), return_exceptions=True)
        for conn in list(self.connections.values()):
            with contextlib.suppress(Exception):
                await conn.close("supervisor_stop")
        for conn in list(self._retired):
            with contextlib.suppress(Exception):
                await conn.close("supervisor_stop")
        self.connections.clear()
        if self._tcp_listener:
            await self._tcp_listener.close()
            self._tcp_listener = None
        if self._udp_listener:
            await self._udp_listener.close()
            self._udp_listener = None
            self._udp_endpoint = None

    # -- peer registry ------------------------------------------------------ #

    def upsert_peer(self, peer: PeerConfig) -> None:
        existing = self.peers.get(peer.node_id)
        if existing is not None:
            # Keep runtime state but accept new endpoint/PSK configuration.
            peer.state = existing.state
            peer.last_error = existing.last_error
            peer.last_attempt = existing.last_attempt
            peer.next_attempt = existing.next_attempt
            peer.connected_at = existing.connected_at
            peer.transport = existing.transport
        self.peers[peer.node_id] = peer

    def remove_peer(self, node_id: str) -> None:
        self.peers.pop(node_id, None)
        conn = self.connections.pop(node_id, None)
        if conn is not None:
            asyncio.create_task(conn.close("peer_removed"))

    def peer_for_server(self, server_id: int) -> PeerConfig | None:
        for peer in self.peers.values():
            if peer.server_id == server_id:
                return peer
        return None

    def connection_for_server(self, server_id: int) -> PeerConnection | None:
        peer = self.peer_for_server(server_id)
        if peer is None:
            return None
        return self.connections.get(peer.node_id)

    def is_connected(self, node_id: str) -> bool:
        conn = self.connections.get(node_id)
        return conn is not None and not conn.closed.is_set()

    # -- inbound ------------------------------------------------------------ #

    async def _on_inbound_tcp(self, link: TcpLink) -> None:
        await self._accept(link, configured=None)

    async def _on_inbound_udp(self, link: UdpLink) -> None:
        await self._accept(link, configured=None)

    async def _accept(self, link: Any, configured: PeerConfig | None) -> None:
        try:
            conn = await PeerConnection.handshake(
                link,
                self.local,
                configured,
                resolve_peer=self._resolve_peer,
                timeout=8.0,
                dialer=False,
            )
        except Exception as exc:
            logger.info("LCHP inbound handshake from %s rejected: %s", getattr(link, "remote", "?"), exc)
            with contextlib.suppress(Exception):
                await link.close()
            return
        await self._register(conn)

    def _resolve_peer(self, hello: dict[str, Any]) -> PeerConfig | None:
        node_id = str(hello.get("node_id", ""))
        peer = self.peers.get(node_id)
        if peer is not None and peer.enabled:
            return peer
        return None

    # -- dialing ------------------------------------------------------------ #

    def _jitter(self, interval: float) -> float:
        return max(0.05, interval * random.uniform(0.9, 1.1))

    async def _dial_loop(self) -> None:
        try:
            while not self._closed:
                now = time.monotonic()
                for peer in list(self.peers.values()):
                    if not peer.dial:
                        if peer.node_id not in self.connections:
                            peer.state = "waiting" if peer.enabled else "disabled"
                        continue
                    if not peer.enabled or peer.node_id in self.connections or peer.node_id in self._dialing:
                        continue
                    if peer.next_attempt is not None and now < peer.next_attempt:
                        continue
                    task = asyncio.create_task(self._dial_peer(peer), name=f"lchp-dial-{peer.name}")
                    self._dial_tasks.add(task)
                    task.add_done_callback(self._dial_tasks.discard)
                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("LCHP dial loop failed")

    async def _dial_peer(self, peer: PeerConfig) -> None:
        if not peer.dial:
            peer.state = "waiting"
            return
        if peer.node_id in self.connections or peer.node_id in self._dialing:
            return
        endpoint = peer.endpoint()
        if endpoint is None:
            peer.state = "error"
            peer.last_error = "未配置端点"
            peer.next_attempt = time.monotonic() + self._jitter(peer.retry_interval)
            return
        host, port = endpoint
        self._dialing.add(peer.node_id)
        peer.state = "dialing"
        peer.last_attempt = time.time()
        peer.last_error = ""
        try:
            last_exc: Exception | None = None
            for transport in peer.transports or ["tcp"]:
                if transport not in ("tcp", "udp"):
                    continue
                link = None
                try:
                    if transport == "tcp":
                        link = await open_tcp_link(host, port, timeout=peer.connect_timeout)
                    else:
                        if self._udp_endpoint is None:
                            continue
                        link = self._udp_endpoint.new_link((host, port), new_connection_id())
                    conn = await PeerConnection.handshake(
                        link,
                        self.local,
                        peer,
                        timeout=peer.connect_timeout,
                        dialer=True,
                    )
                    await self._register(conn)
                    if peer.node_id in self.connections:
                        return
                    last_exc = PeerError("connection lost during registration")
                except Exception as exc:
                    last_exc = exc
                    if link is not None:
                        with contextlib.suppress(Exception):
                            await link.close()
                finally:
                    if link is not None and peer.node_id not in self.connections:
                        with contextlib.suppress(Exception):
                            await link.close()
            peer.state = "error"
            peer.last_error = str(last_exc or "连接失败")[:240]
            logger.info("LCHP dial %s failed: %s", peer.name or peer.node_id, peer.last_error)
        finally:
            self._dialing.discard(peer.node_id)
            if peer.node_id not in self.connections:
                peer.next_attempt = time.monotonic() + self._jitter(peer.retry_interval)

    # -- registration / dedup ----------------------------------------------- #

    async def _register(self, conn: PeerConnection) -> None:
        node_id = conn.peer.node_id
        async with self._lock:
            existing = self.connections.get(node_id)
            stale = (
                existing is not None
                and time.monotonic() - existing.last_recv > max(10.0, existing.peer.keepalive * 2.5)
            )
            if existing is not None and existing is not conn and not existing.closed.is_set() and not stale:
                # Both ends compute the same session_id, so keeping the smaller
                # one converges no matter which physical connection arrives first.
                keep_new = conn.connection_key < existing.connection_key
                winner, loser = (conn, existing) if keep_new else (existing, conn)
                if loser is conn:
                    if conn._streams:
                        conn._retired = True
                        self._retired.add(conn)
                        logger.info("LCHP duplicate connection to %s kept until streams drain", node_id)
                        return
                    with contextlib.suppress(Exception):
                        await conn.close("duplicate")
                    logger.info("LCHP duplicate connection to %s dropped", node_id)
                    return
                self.connections[node_id] = conn
                if existing._streams:
                    existing._retired = True
                    self._retired.add(existing)
                    logger.info("LCHP duplicate connection to %s kept until streams drain", node_id)
                else:
                    with contextlib.suppress(Exception):
                        await existing.close("duplicate")
            else:
                self.connections[node_id] = conn
                if existing is not None and existing is not conn and not existing.closed.is_set():
                    with contextlib.suppress(Exception):
                        await existing.close("stale_connection")
            peer = self.peers.get(node_id) or conn.peer
            peer.state = "connected"
            peer.connected_at = time.time()
            peer.transport = conn.transport
            peer.last_error = ""
            peer.next_attempt = None
            self.peers[node_id] = peer
        await self._attach_services(conn)
        conn.start()
        if self._connected_hook is not None:
            with contextlib.suppress(Exception):
                result = self._connected_hook(conn)
                if asyncio.iscoroutine(result):
                    await result
        task = asyncio.create_task(self._watch(conn), name=f"lchp-watch-{node_id}")
        self._watch_tasks.add(task)
        task.add_done_callback(self._watch_tasks.discard)
        logger.info(
            "LCHP peer %s connected over %s (session %s)",
            conn.peer.name or node_id,
            conn.transport,
            conn.session_id[:8],
        )

    async def _attach_services(self, conn: PeerConnection) -> None:
        if self._service_provider is None:
            return
        try:
            services = self._service_provider(conn)
            if asyncio.iscoroutine(services):
                services = await services
            for name, handler in (services or {}).items():
                conn.register_service(name, handler)
        except Exception:
            logger.exception("LCHP service registration failed")

    async def _watch(self, conn: PeerConnection) -> None:
        await conn.closed.wait()
        node_id = conn.peer.node_id
        self._retired.discard(conn)
        async with self._lock:
            if self.connections.get(node_id) is conn:
                self.connections.pop(node_id, None)
                peer = self.peers.get(node_id)
                if peer is not None:
                    peer.state = "waiting" if not peer.dial else "disconnected"
                    peer.last_error = conn._close_reason[:240] if conn._close_reason else "连接已断开"
                    peer.next_attempt = time.monotonic() + self._jitter(peer.retry_interval)
                    peer.connected_at = None
        if self._disconnected_hook is not None:
            with contextlib.suppress(Exception):
                result = self._disconnected_hook(conn)
                if asyncio.iscoroutine(result):
                    await result

    # -- observability / streams -------------------------------------------- #

    async def open_stream(
        self,
        node_id: str,
        service: str,
        metadata: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> Any:
        last_error: Exception | None = None
        for _ in range(3):
            conn = self.connections.get(node_id)
            if conn is None or conn.closed.is_set():
                last_error = PeerError("LCHP peer 未连接")
                await asyncio.sleep(0.2)
                continue
            try:
                stream = await conn.open_stream(service, metadata, timeout=timeout)
                if getattr(stream, "closed", False):
                    raise PeerError("stream closed during setup")
                return stream
            except Exception as exc:
                last_error = exc
                await asyncio.sleep(0.2)
        raise last_error or PeerError("LCHP peer 未连接")

    async def open_stream_for_server(
        self,
        server_id: int,
        service: str,
        metadata: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> Any:
        peer = self.peer_for_server(server_id)
        if peer is None:
            raise PeerError("该实例未配置 LunaConn 节点")
        return await self.open_stream(peer.node_id, service, metadata, timeout=timeout)

    def status(self) -> dict[str, Any]:
        peers = []
        for peer in sorted(self.peers.values(), key=lambda p: p.name or p.node_id):
            conn = self.connections.get(peer.node_id)
            data = {
                "node_id": peer.node_id,
                "name": peer.name,
                "server_id": peer.server_id,
                "endpoints": list(peer.endpoints),
                "transports": list(peer.transports),
                "services": list(peer.services),
                "retry_interval": peer.retry_interval,
                "enabled": peer.enabled,
                "dial": peer.dial,
                "state": peer.state,
                "last_error": peer.last_error,
                "last_attempt": peer.last_attempt,
                "next_attempt": peer.next_attempt,
                "connected_at": peer.connected_at,
                "transport": peer.transport,
            }
            if conn is not None and not conn.closed.is_set():
                data.update(conn.stats())
                data["state"] = "connected"
            peers.append(data)
        return {
            "node_id": self.local.node_id,
            "node_name": self.local.name,
            "role": self.local.role,
            "host": self.host,
            "port": self.port,
            "tcp": self._tcp_listener is not None,
            "udp": self._udp_listener is not None,
            "started_at": self._started_at,
            "connected": len(self.connections),
            "peers": peers,
            "last_error": self.last_error,
        }
