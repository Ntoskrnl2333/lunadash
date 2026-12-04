"""Built-in LCHP services: control, status, SSH/RDP proxies and file RPC."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import platform
import shutil
import socket
import time
from pathlib import Path
from typing import Any, Callable, Awaitable

from .protocol import ProtocolError
from .session import Stream, StreamError

logger = logging.getLogger(__name__)

MAX_RPC = 8 * 1024 * 1024
FILE_CHUNK = 256 * 1024


# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #


def _windows_memory() -> tuple[float, float]:
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        total = max(1, status.ullTotalPhys)
        used = total - status.ullAvailPhys
        return used / total * 100.0, total / (1024**3)
    except Exception:
        return 0.0, 0.0


def sample_status() -> dict[str, Any]:
    """Collect a portable status sample without requiring psutil."""
    cpu = 0.0
    mem = 0.0
    mem_total = 0.0
    disk = 0.0
    net_rx = 0.0
    net_tx = 0.0
    try:
        import psutil  # type: ignore

        cpu = float(psutil.cpu_percent(interval=None))
        memory = psutil.virtual_memory()
        mem = float(memory.percent)
        mem_total = float(memory.total) / (1024**3)
        disk = float(psutil.disk_usage(os.path.abspath(os.sep)).percent)
        counters = psutil.net_io_counters()
        if counters:
            net_rx = float(counters.bytes_recv) / 1024.0
            net_tx = float(counters.bytes_sent) / 1024.0
    except Exception:
        if os.name == "nt":
            mem, mem_total = _windows_memory()
            try:
                cpu = float(os.getloadavg()[0]) if hasattr(os, "getloadavg") else 0.0
            except Exception:
                cpu = 0.0
        try:
            usage = shutil.disk_usage(os.path.abspath(os.sep))
            disk = usage.used / max(1, usage.total) * 100.0
        except Exception:
            disk = 0.0
    return {
        "cpu": round(max(0.0, min(100.0, cpu)), 2),
        "mem": round(max(0.0, min(100.0, mem)), 2),
        "disk": round(max(0.0, min(100.0, disk)), 2),
        "net_rx": round(net_rx, 2),
        "net_tx": round(net_tx, 2),
        "os": platform.platform(),
        "hostname": socket.gethostname(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "mem_total_gb": round(mem_total, 2),
        "ts": time.time(),
    }


class StatusSampler:
    """Turns cumulative counters into per-second rates between samples."""

    def __init__(self) -> None:
        self._last: dict[str, float] | None = None
        self._last_ts: float | None = None
        self._last_cpu: tuple[int, int] | None = None

    def _windows_cpu(self) -> float:
        try:
            import ctypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("low", ctypes.c_ulong), ("high", ctypes.c_ulong)]

            idle = FILETIME()
            kernel = FILETIME()
            user = FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return 0.0
            def ticks(value: "FILETIME") -> int:
                return (value.high << 32) | value.low
            idle_ticks = ticks(idle)
            total = ticks(kernel) + ticks(user)
            if self._last_cpu is None:
                self._last_cpu = (idle_ticks, total)
                return 0.0
            prev_idle, prev_total = self._last_cpu
            self._last_cpu = (idle_ticks, total)
            delta_total = max(1, total - prev_total)
            return max(0.0, min(100.0, (1.0 - (idle_ticks - prev_idle) / delta_total) * 100.0))
        except Exception:
            return 0.0

    def sample(self) -> dict[str, Any]:
        payload = sample_status()
        now = time.monotonic()
        if os.name == "nt" and not payload.get("cpu"):
            payload["cpu"] = round(self._windows_cpu(), 2)
        if self._last is not None and self._last_ts is not None:
            elapsed = max(0.2, now - self._last_ts)
            for key in ("net_rx", "net_tx"):
                payload[key] = round(
                    max(0.0, (float(payload.get(key, 0.0)) - self._last[key]) / elapsed), 2
                )
        self._last = {k: float(payload.get(k, 0.0)) for k in ("net_rx", "net_tx")}
        self._last_ts = now
        return payload


def status_service(interval: float = 5.0, extra: dict[str, Any] | None = None):
    sampler = StatusSampler()

    async def handler(stream: Stream, metadata: dict[str, Any]) -> None:
        try:
            while not stream.closed:
                payload = sampler.sample()
                if extra:
                    payload.update(extra)
                await stream.write(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
                await asyncio.sleep(max(1.0, float(interval)))
        finally:
            with contextlib.suppress(Exception):
                await stream.close()

    return handler


async def read_status_lines(stream: Stream, timeout: float | None = None):
    """Yield decoded status objects until the stream ends."""
    buffer = bytearray()
    while True:
        chunk = await stream.read(8192, timeout=timeout)
        if not chunk:
            return
        buffer.extend(chunk)
        while b"\n" in buffer:
            raw, _, rest = buffer.partition(b"\n")
            buffer = bytearray(rest)
            try:
                value = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(value, dict):
                yield value


# --------------------------------------------------------------------------- #
# TCP proxy services (SSH/RDP)
# --------------------------------------------------------------------------- #


async def _copy_stream_to_writer(stream: Stream, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await stream.read(16384)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    finally:
        with contextlib.suppress(Exception):
            writer.write_eof()


async def _copy_reader_to_stream(reader: asyncio.StreamReader, stream: Stream) -> None:
    try:
        while True:
            data = await reader.read(16384)
            if not data:
                break
            await stream.write(data)
    finally:
        with contextlib.suppress(Exception):
            await stream.close()


def proxy_service(host: str, port: int, allowed_ports: list[int] | None = None):
    # The peer chooses the port in the OPEN metadata. Without an allowlist that
    # turns "rdp" into "any loopback port", so only the configured port and the
    # explicitly permitted extras may be reached.
    allowed = {int(port)} | {int(p) for p in (allowed_ports or [])}

    async def handler(stream: Stream, metadata: dict[str, Any]) -> None:
        try:
            target_port = int(metadata.get("port") or port)
        except (TypeError, ValueError):
            target_port = port
        if target_port not in allowed:
            logger.warning(
                "LCHP proxy refused port %s for %s:%s (allowed: %s)",
                target_port,
                host,
                port,
                sorted(allowed),
            )
            with contextlib.suppress(Exception):
                await stream.close()
            raise StreamError(f"不允许通过 {host} 访问端口 {target_port}")
        logger.info("LCHP proxy opening %s:%s for stream %s", host, target_port, stream.stream_id)
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, target_port), timeout=8.0
            )
        except Exception as exc:
            logger.warning("LCHP proxy connect %s:%s failed: %s", host, target_port, exc)
            with contextlib.suppress(Exception):
                await stream.close()
            raise StreamError(f"无法连接本地 {host}:{target_port}：{exc}") from exc
        logger.info("LCHP proxy connected %s:%s", host, target_port)
        try:
            await asyncio.gather(
                _copy_stream_to_writer(stream, writer),
                _copy_reader_to_stream(reader, stream),
            )
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await stream.close()

    return handler


# --------------------------------------------------------------------------- #
# file RPC
# --------------------------------------------------------------------------- #


class FileAccessError(Exception):
    pass


class FileService:
    def __init__(self, roots: list[str], allow_write: bool = True) -> None:
        self.roots = [Path(root).expanduser().resolve() for root in roots if root]
        self.allow_write = allow_write

    def _resolve(self, path: str, root_name: str | None = None) -> Path:
        if not self.roots:
            raise FileAccessError("文件服务未配置允许的根目录")
        root = self.roots[0]
        if root_name:
            for candidate in self.roots:
                if candidate.name == root_name:
                    root = candidate
                    break
            else:
                raise FileAccessError("未知的文件根目录")
        relative = str(path or ".").replace("\\", "/")
        if relative.startswith("/"):
            relative = relative.lstrip("/")
        target = (root / relative).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise FileAccessError("路径越界") from exc
        return target

    async def handle(self, stream: Stream, metadata: dict[str, Any]) -> None:
        root_name = str(metadata.get("root") or "") or None
        try:
            while not stream.closed:
                length = int.from_bytes(await stream.read_exact(4), "big")
                if length <= 0 or length > MAX_RPC:
                    raise FileAccessError("RPC 消息过大")
                request = json.loads((await stream.read_exact(length)).decode("utf-8"))
                if not isinstance(request, dict):
                    raise FileAccessError("RPC 请求必须是对象")
                response = await self._dispatch(request, root_name)
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                await stream.write(len(encoded).to_bytes(4, "big") + encoded)
        except asyncio.CancelledError:
            raise
        except (asyncio.IncompleteReadError, StreamError):
            pass
        except Exception as exc:
            logger.info("LCHP file service ended: %s", exc)
        finally:
            with contextlib.suppress(Exception):
                await stream.close()

    async def _dispatch(self, req: dict[str, Any], root_name: str | None) -> dict[str, Any]:
        root_name = str(req.get("root") or root_name or "") or None
        op = str(req.get("op", ""))
        try:
            if op == "roots":
                return {
                    "ok": True,
                    "roots": [{"name": p.name, "path": str(p)} for p in self.roots],
                }
            if op == "list":
                target = self._resolve(str(req.get("path", ".")), root_name)
                if not target.is_dir():
                    raise FileAccessError("不是目录")
                entries = []
                for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                    try:
                        stat = item.stat()
                        entries.append(
                            {
                                "name": item.name,
                                "path": str(item.relative_to(target)).replace("\\", "/"),
                                "dir": item.is_dir(),
                                "size": stat.st_size,
                                "mtime": stat.st_mtime,
                            }
                        )
                    except OSError:
                        continue
                return {"ok": True, "path": str(req.get("path", ".")), "entries": entries}
            if op == "stat":
                target = self._resolve(str(req.get("path", ".")), root_name)
                stat = target.stat()
                return {
                    "ok": True,
                    "name": target.name,
                    "dir": target.is_dir(),
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                }
            if op == "read":
                target = self._resolve(str(req.get("path", "")), root_name)
                size = target.stat().st_size
                if size > MAX_RPC:
                    raise FileAccessError("文件过大，请使用分片读取")
                return {
                    "ok": True,
                    "data": base64.b64encode(target.read_bytes()).decode("ascii"),
                    "size": size,
                }
            if op == "write":
                if not self.allow_write:
                    raise FileAccessError("文件服务禁止写入")
                target = self._resolve(str(req.get("path", "")), root_name)
                data = base64.b64decode(str(req.get("data", "")), validate=True)
                if len(data) > MAX_RPC:
                    raise FileAccessError("文件过大")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                return {"ok": True, "size": len(data)}
            if op == "mkdir":
                if not self.allow_write:
                    raise FileAccessError("文件服务禁止写入")
                self._resolve(str(req.get("path", "")), root_name).mkdir(parents=True, exist_ok=True)
                return {"ok": True}
            if op == "delete":
                if not self.allow_write:
                    raise FileAccessError("文件服务禁止写入")
                target = self._resolve(str(req.get("path", "")), root_name)
                if target in self.roots:
                    raise FileAccessError("不能删除文件根目录")
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
                return {"ok": True}
            if op == "rename":
                if not self.allow_write:
                    raise FileAccessError("文件服务禁止写入")
                src = self._resolve(str(req.get("path", "")), root_name)
                dst = self._resolve(str(req.get("to", "")), root_name)
                if src in self.roots:
                    raise FileAccessError("不能移动文件根目录")
                src.rename(dst)
                return {"ok": True}
            return {"ok": False, "error": f"未知操作：{op}"}
        except FileAccessError as exc:
            return {"ok": False, "error": str(exc)}
        except FileNotFoundError:
            return {"ok": False, "error": "文件不存在"}
        except PermissionError:
            return {"ok": False, "error": "权限不足"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200]}


async def file_rpc(stream: Stream, request: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    encoded = json.dumps(request, ensure_ascii=False).encode("utf-8")
    await stream.write(len(encoded).to_bytes(4, "big") + encoded)
    length = int.from_bytes(await stream.read_exact(4, timeout=timeout), "big")
    if length <= 0 or length > MAX_RPC:
        raise StreamError("文件 RPC 响应过大")
    return json.loads((await stream.read_exact(length, timeout=timeout)).decode("utf-8"))


# --------------------------------------------------------------------------- #
# control
# --------------------------------------------------------------------------- #


def control_service(local_name: str, local_node_id: str):
    async def handler(stream: Stream, metadata: dict[str, Any]) -> None:
        try:
            await stream.write(
                json.dumps(
                    {"ok": True, "node_id": local_node_id, "name": local_name, "ts": time.time()}
                ).encode()
                + b"\n"
            )
            while not stream.closed:
                data = await stream.read(4096)
                if not data:
                    break
                try:
                    request = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(request, dict) and request.get("op") == "ping":
                    await stream.write(json.dumps({"ok": True, "ts": time.time()}).encode() + b"\n")
        finally:
            with contextlib.suppress(Exception):
                await stream.close()

    return handler


def build_default_services(
    *,
    node_name: str,
    node_id: str,
    ssh_host: str = "127.0.0.1",
    ssh_port: int = 22,
    ssh_allowed_ports: list[int] | None = None,
    rdp_host: str = "127.0.0.1",
    rdp_port: int = 3389,
    rdp_allowed_ports: list[int] | None = None,
    file_roots: list[str] | None = None,
    file_write: bool = True,
    status_interval: float = 5.0,
) -> dict[str, Callable[[Stream, dict[str, Any]], Awaitable[None]]]:
    services: dict[str, Callable[[Stream, dict[str, Any]], Awaitable[None]]] = {
        "control": control_service(node_name, node_id),
        "status": status_service(status_interval),
        "ssh": proxy_service(ssh_host, ssh_port, ssh_allowed_ports),
        "rdp": proxy_service(rdp_host, rdp_port, rdp_allowed_ports),
    }
    if file_roots:
        services["file"] = FileService(file_roots, allow_write=file_write).handle
    return services
