#!/usr/bin/env python3
"""LunaConn agent: the sub-machine side of the LCHP hybrid port.

Run from the repository root or copy this file together with the ``app``
package.  Configuration is a small YAML file; see ``lunaconn.yaml.example``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml  # type: ignore

from app.lchp import (  # noqa: E402
    LocalIdentity,
    PeerConfig,
    PeerSupervisor,
    build_default_services,
)

logger = logging.getLogger("lunaconn-agent")


def _load_config(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit("配置文件必须是 YAML 映射")
    return data


def _peer_from_dict(item: dict[str, Any], default_retry: float) -> PeerConfig:
    node_id = str(item.get("node_id") or item.get("id") or "").strip()
    if not node_id:
        raise SystemExit("peer 缺少 node_id")
    psk = str(item.get("psk") or "")
    if len(psk.encode("utf-8")) < 8:
        raise SystemExit(f"peer {node_id} 的 psk 太短")
    dial = bool(item.get("dial", True))
    endpoints = [str(v) for v in (item.get("endpoints") or []) if str(v).strip()]
    if dial and not endpoints:
        raise SystemExit(f"peer {node_id} 主动拨号但未配置 endpoints；若由对方拨入请设置 dial: false")
    return PeerConfig(
        node_id=node_id,
        name=str(item.get("name") or node_id[:8]),
        endpoints=endpoints,
        transports=[str(v) for v in (item.get("transports") or ["udp", "tcp"]) if str(v) in ("tcp", "udp")]
        or ["udp", "tcp"],
        psk=psk.encode("utf-8"),
        services=[str(v) for v in (item.get("services") or ["control", "status", "ssh", "rdp", "file"])],
        retry_interval=float(item.get("retry_interval") or default_retry),
        connect_timeout=float(item.get("connect_timeout") or 8.0),
        keepalive=float(item.get("keepalive") or 5.0),
        enabled=bool(item.get("enabled", True)),
        dial=dial,
    )


async def _run(args: argparse.Namespace) -> None:
    config = _load_config(Path(args.config))
    node_cfg = config.get("node") or {}
    node_id = str(node_cfg.get("id") or node_cfg.get("node_id") or "").strip()
    if not node_id:
        raise SystemExit("配置 node.id 不能为空（LunaDash 侧需要相同的 node_id）")
    name = str(node_cfg.get("name") or node_id[:8])
    listen = str(node_cfg.get("listen") or "0.0.0.0")
    port = int(node_cfg.get("port") or 17890)
    retry = float(config.get("retry_interval") or 10.0)

    services_cfg = config.get("services") or {}
    requested = {str(v) for v in (services_cfg.get("enabled") or ["control", "status", "ssh", "rdp", "file"])}
    services = build_default_services(
        node_name=name,
        node_id=node_id,
        ssh_host=str(services_cfg.get("ssh_host") or "127.0.0.1"),
        ssh_port=int(services_cfg.get("ssh_port") or 22),
        ssh_allowed_ports=[int(v) for v in (services_cfg.get("ssh_allowed_ports") or [])],
        rdp_host=str(services_cfg.get("rdp_host") or "127.0.0.1"),
        rdp_port=int(services_cfg.get("rdp_port") or 3389),
        rdp_allowed_ports=[int(v) for v in (services_cfg.get("rdp_allowed_ports") or [])],
        file_roots=[str(v) for v in (services_cfg.get("file_roots") or [])],
        file_write=bool(services_cfg.get("file_write", True)),
        status_interval=float(services_cfg.get("status_interval") or 5.0),
    )
    services = {k: v for k, v in services.items() if k in requested}

    local = LocalIdentity(node_id=node_id, name=name, role="conn", port=port)
    supervisor = PeerSupervisor(local, host=listen, port=port)
    supervisor.set_service_provider(lambda conn: services)

    peer_items: list[dict[str, Any]] = []
    if config.get("dash"):
        peer_items.append(config["dash"])
    peer_items.extend(config.get("peers") or [])
    if not peer_items:
        raise SystemExit("配置中至少要有一个 dash 或 peers 条目")
    for item in peer_items:
        if not isinstance(item, dict):
            continue
        supervisor.upsert_peer(_peer_from_dict(item, retry))

    await supervisor.start()
    logger.info(
        "LunaConn agent %s (%s) listening on %s:%s, %d peer(s)",
        name,
        node_id,
        listen,
        port,
        len(supervisor.peers),
    )
    logger.info("services: %s", ", ".join(sorted(services)) or "(none)")

    stop = asyncio.Event()

    def _request_stop(*_args: Any) -> None:
        stop.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, _request_stop)

    status_task = asyncio.create_task(_status_loop(supervisor), name="lunaconn-status")
    try:
        await stop.wait()
    finally:
        status_task.cancel()
        with contextlib.suppress(BaseException):
            await status_task
        await supervisor.stop()
        logger.info("LunaConn agent stopped")


async def _status_loop(supervisor: PeerSupervisor) -> None:
    while True:
        await asyncio.sleep(30)
        data = supervisor.status()
        connected = [p["name"] for p in data["peers"] if p["state"] == "connected"]
        logger.info(
            "peer status: %s",
            ", ".join(connected) if connected else "等待 LunaDash（每 %.0fs 重试）"
            % (data["peers"][0]["retry_interval"] if data["peers"] else 10),
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="LunaConn LCHP agent")
    parser.add_argument("--config", default="lunaconn.yaml", help="YAML 配置文件")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
