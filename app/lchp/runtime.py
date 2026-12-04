"""LunaDash runtime for the LCHP hybrid port.

This module owns the single peer supervisor and the LunaDash-side adapters:
status ingestion, RDP loopback tunnels, SSH streams and file RPC.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import settings
from ..core.store import store
from ..db import SessionLocal
from ..models import LunaPeer, Server
from ..security import vault
from . import (
    DEFAULT_PORT,
    LocalIdentity,
    PeerConfig,
    PeerError,
    PeerSupervisor,
    Stream,
    file_rpc,
    read_status_lines,
)

logger = logging.getLogger(__name__)


def _split_endpoint(value: str) -> tuple[str, int] | None:
    value = (value or "").strip()
    if not value:
        return None
    if value.startswith("["):
        host, _, rest = value[1:].partition("]")
        port = rest.lstrip(":")
    else:
        host, _, port = value.rpartition(":")
    try:
        return host, int(port or DEFAULT_PORT)
    except ValueError:
        return None


class RdpTunnel:
    """Loopback listener that feeds one RDP client through an LCHP stream."""

    def __init__(self, stream: Stream) -> None:
        self.stream = stream
        self.host = "127.0.0.1"
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._used = False
        self._closed = False

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._on_client, self.host, 0)
        if self._server.sockets:
            self.port = int(self._server.sockets[0].getsockname()[1])

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._used or self._closed:
            with contextlib.suppress(Exception):
                writer.close()
            return
        self._used = True
        try:
            await asyncio.gather(
                self._stream_to_writer(writer),
                self._reader_to_stream(reader),
            )
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await self.close()

    async def _stream_to_writer(self, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await self.stream.read(32768)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        finally:
            with contextlib.suppress(Exception):
                writer.write_eof()

    async def _reader_to_stream(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                data = await reader.read(32768)
                if not data:
                    break
                await self.stream.write(data)
        finally:
            with contextlib.suppress(Exception):
                await self.stream.close()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        with contextlib.suppress(Exception):
            await self.stream.close()


class LunaRuntime:
    def __init__(self) -> None:
        self.supervisor: PeerSupervisor | None = None
        self.node_id = ""
        self.node_name = ""
        self._status_tasks: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._started = False

    # -- identity ----------------------------------------------------------- #

    def _load_identity(self) -> tuple[str, str, str]:
        path: Path = settings.lchp_node_path
        data: dict[str, Any] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            data = {}
        node_id = str(data.get("node_id") or "")
        if not node_id:
            node_id = str(uuid.uuid4())
        name = str(data.get("name") or f"lunadash-{socket.gethostname()}")
        role = str(data.get("role") or "dash")
        try:
            path.write_text(
                json.dumps({"node_id": node_id, "name": name, "role": role}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            logger.debug("LCHP node identity could not be persisted", exc_info=True)
        return node_id, name, role

    # -- lifecycle ---------------------------------------------------------- #

    async def start(self) -> None:
        if self._started or not settings.lchp_enabled:
            return
        self._started = True
        self._loop = asyncio.get_running_loop()
        self.node_id, self.node_name, role = self._load_identity()
        local = LocalIdentity(
            node_id=self.node_id,
            name=self.node_name,
            role=role,
            services=["control"],
            port=settings.lchp_port,
        )
        self.supervisor = PeerSupervisor(
            local,
            host=settings.lchp_host,
            port=settings.lchp_port,
        )
        self.supervisor.set_service_provider(self._services_for_connection)
        self.supervisor.on_connected(self._on_connected)
        self.supervisor.on_disconnected(self._on_disconnected)
        await self.supervisor.start()
        await asyncio.to_thread(self.reload_peers)

    async def disconnect_all(self, reason: str = "vault_locked") -> None:
        if self.supervisor is None:
            return
        for peer in self.supervisor.peers.values():
            peer.psk = b""
            peer.enabled = False
        for conn in list(self.supervisor.connections.values()):
            with contextlib.suppress(Exception):
                await conn.close(reason)

    async def stop(self) -> None:
        for task in list(self._status_tasks):
            task.cancel()
        self._status_tasks.clear()
        if self.supervisor is not None:
            await self.supervisor.stop()
            self.supervisor = None
        self._started = False

    # -- peer configuration ------------------------------------------------- #

    def reload_peers(self) -> None:
        if self.supervisor is None:
            return
        with SessionLocal() as db:
            rows = list(db.query(LunaPeer).order_by(LunaPeer.name).all())
        seen: set[str] = set()
        for row in rows:
            seen.add(row.node_id)
            psk = b""
            error = ""
            if row.psk_enc and vault.unlocked():
                try:
                    psk = vault.decrypt_str(row.psk_enc).encode("utf-8")
                except Exception:
                    error = "PSK 无法解密，请重新保存"
            elif row.psk_enc:
                error = "凭据库已锁定，无法读取 PSK"
            endpoints = _loads_list(row.endpoints_json)
            transports = _loads_list(row.transports_json) or ["udp", "tcp"]
            services = _loads_list(row.services_json)
            peer = PeerConfig(
                node_id=row.node_id,
                name=row.name or row.node_id[:8],
                endpoints=endpoints,
                transports=transports,
                psk=psk,
                services=services,
                retry_interval=float(row.retry_interval or settings.lchp_retry_interval),
                enabled=bool(row.enabled) and bool(psk),
                dial=bool(getattr(row, "dial", True)),
                server_id=row.server_id,
            )
            if error:
                peer.state = "error"
                peer.last_error = error
            self.supervisor.upsert_peer(peer)
            if not peer.enabled and self.supervisor.connections.get(row.node_id):
                self._close_threadsafe(row.node_id, "peer_disabled")
        for node_id in list(self.supervisor.peers):
            if node_id not in seen:
                self.supervisor.remove_peer(node_id)
        # A live connection keeps the PeerConfig it handshook with, so a service
        # list change only takes effect if that connection is closed.
        for node_id, conn in list(self.supervisor.connections.items()):
            updated = self.supervisor.peers.get(node_id)
            if updated is None:
                continue
            if set(updated.services) != set(conn.peer.services):
                self._close_threadsafe(node_id, "peer_config_changed")

    def _close_threadsafe(self, node_id: str, reason: str) -> None:
        """Close a live connection from a non-async call site."""
        loop = self._loop
        conn = self.supervisor.connections.get(node_id) if self.supervisor else None
        if loop is None or loop.is_closed() or conn is None:
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(conn.close(reason))
            )
    def peer_summary(self, row: LunaPeer) -> dict[str, Any]:
        endpoints = _loads_list(row.endpoints_json)
        transports = _loads_list(row.transports_json)
        services = _loads_list(row.services_json)
        state: dict[str, Any] = {}
        if self.supervisor is not None:
            state = next(
                (p for p in self.supervisor.status()["peers"] if p["node_id"] == row.node_id),
                {},
            )
        return {
            "id": row.id,
            "node_id": row.node_id,
            "name": row.name,
            "endpoints": endpoints,
            "transports": transports,
            "services": services,
            "retry_interval": row.retry_interval,
            "enabled": bool(row.enabled),
            "dial": bool(getattr(row, "dial", True)),
            "server_id": row.server_id,
            "psk_set": bool(row.psk_enc),
            "state": state.get(
                "state",
                "disabled"
                if not row.enabled
                else ("waiting" if not bool(getattr(row, "dial", True)) else "idle"),
            ),
            "last_error": state.get("last_error", ""),
            "transport": state.get("transport", ""),
            "connected_at": state.get("connected_at"),
            "rtt_ms": state.get("rtt_ms"),
            "bytes_in": state.get("bytes_in", 0),
            "bytes_out": state.get("bytes_out", 0),
            "streams": state.get("streams", 0),
        }

    def status(self) -> dict[str, Any]:
        if self.supervisor is None:
            return {
                "enabled": settings.lchp_enabled,
                "node_id": self.node_id,
                "node_name": self.node_name,
                "port": settings.lchp_port,
                "connected": 0,
                "peers": [],
            }
        data = self.supervisor.status()
        data["enabled"] = settings.lchp_enabled
        return data

    async def test_peer(self, node_id: str) -> dict[str, Any]:
        if self.supervisor is None:
            return {"ok": False, "detail": "LCHP 未启动"}
        started = time.monotonic()
        try:
            stream = await self.supervisor.open_stream(node_id, "control", timeout=8.0)
            try:
                data = await stream.read(4096, timeout=5.0)
            finally:
                await stream.close()
            latency = int((time.monotonic() - started) * 1000)
            return {"ok": True, "latency_ms": latency, "detail": data.decode("utf-8", "replace")[:300]}
        except Exception as exc:
            return {"ok": False, "detail": str(exc)[:240]}

    # -- services / hooks --------------------------------------------------- #

    def _services_for_connection(self, conn: Any) -> dict[str, Any]:
        # LunaDash is primarily a consumer.  The control service lets an agent
        # verify the reverse direction and lets the panel test a peer.
        return {"control": _dash_control_service(self.node_id, self.node_name)}

    async def _on_connected(self, conn: Any) -> None:
        server_id = conn.peer.server_id
        if server_id is None:
            return
        task = asyncio.create_task(
            self._consume_status(conn, server_id), name=f"lchp-status-{server_id}"
        )
        self._status_tasks.add(task)
        task.add_done_callback(self._status_tasks.discard)

    async def _on_disconnected(self, conn: Any) -> None:
        server_id = conn.peer.server_id
        if server_id is None:
            return
        await asyncio.to_thread(self._set_online, server_id, False)

    async def _consume_status(self, conn: Any, server_id: int) -> None:
        while not conn.closed.is_set():
            try:
                stream = await conn.open_stream("status", timeout=10.0)
                async for status in read_status_lines(stream):
                    await asyncio.to_thread(self._apply_status, server_id, status)
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("LCHP status stream for server %s failed: %s", server_id, exc)
                await asyncio.sleep(3.0)

    def _apply_status(self, server_id: int, data: dict[str, Any]) -> None:
        numeric = {
            key: float(data[key])
            for key in ("cpu", "mem", "disk", "net_rx", "net_tx")
            if isinstance(data.get(key), (int, float))
        }
        if numeric:
            store.push(server_id, numeric, float(data.get("ts") or time.time()))
        with SessionLocal() as db:
            server = db.get(Server, server_id)
            if server is None:
                return
            server.online = True
            server.last_seen = datetime.now(timezone.utc)
            info = {
                "hostname": data.get("hostname", ""),
                "os": data.get("os", ""),
                "arch": data.get("arch", ""),
                "kernel": data.get("kernel", ""),
                "cpu_cores": data.get("cpu_cores", 0),
                "mem_total_gb": data.get("mem_total_gb", 0),
                "lchp": True,
            }
            server.sysinfo = json.dumps({k: v for k, v in info.items() if v not in ("", 0, None)}, ensure_ascii=False)
            db.commit()

    def _set_online(self, server_id: int, online: bool) -> None:
        with SessionLocal() as db:
            server = db.get(Server, server_id)
            if server is not None:
                server.online = online
                db.commit()

    # -- tunnels / RPC ------------------------------------------------------ #

    async def open_rdp_endpoint(self, server_id: int, target_port: int = 3389) -> RdpTunnel:
        if self.supervisor is None:
            raise PeerError("LCHP 未启动")
        stream = await self.supervisor.open_stream_for_server(
            server_id, "rdp", {"port": int(target_port)}, timeout=15.0
        )
        tunnel = RdpTunnel(stream)
        await tunnel.start()
        return tunnel

    async def open_ssh_stream(self, server_id: int, target_port: int = 22) -> Stream:
        if self.supervisor is None:
            raise PeerError("LCHP 未启动")
        return await self.supervisor.open_stream_for_server(
            server_id, "ssh", {"port": int(target_port)}, timeout=12.0
        )

    async def file_request(self, server_id: int, request: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
        if self.supervisor is None:
            raise PeerError("LCHP 未启动")
        stream = await self.supervisor.open_stream_for_server(server_id, "file", timeout=12.0)
        try:
            return await file_rpc(stream, request, timeout=timeout)
        finally:
            with contextlib.suppress(Exception):
                await stream.close()


def _dash_control_service(node_id: str, node_name: str):
    async def handler(stream: Stream, metadata: dict[str, Any]) -> None:
        try:
            await stream.write(
                json.dumps(
                    {"ok": True, "node_id": node_id, "name": node_name, "ts": time.time()}
                ).encode()
                + b"\n"
            )
            while not stream.closed:
                data = await stream.read(4096)
                if not data:
                    break
        finally:
            with contextlib.suppress(Exception):
                await stream.close()

    return handler


def _loads_list(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


runtime = LunaRuntime()
