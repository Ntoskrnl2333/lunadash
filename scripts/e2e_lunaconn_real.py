"""Smoke test LunaConn against a real RDP target through the panel API.

Example::

    .venv\\Scripts\\python.exe scripts\\e2e_lunaconn_real.py \
        --base http://127.0.0.1:8899 --host 192.168.2.254 --user admin --password '***'

It creates a temporary LunaConn instance, runs POST /api/servers/{id}/test, opens
the WebSocket, decodes the first desktop frame and writes a PNG for inspection.
The temporary instance is deleted afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import http.cookiejar
import io
import json
import sys
import time
import urllib.error
import urllib.request

try:
    import websockets
except ImportError:  # pragma: no cover
    print("FAIL: websockets missing", file=sys.stderr)
    raise SystemExit(2)

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def req(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with self.opener.open(request, timeout=90) as response:
                raw = response.read().decode()
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, {"raw": raw}

    def cookie(self) -> str:
        for item in self.jar:
            if item.name == "ld_token":
                return f"ld_token={item.value}"
        return ""


def recv_frame(ws):
    async def _inner():
        while True:
            message = await ws.recv()
            if isinstance(message, bytes):
                return message
            if isinstance(message, str) and '"error"' in message:
                raise SystemExit(f"LunaConn error frame: {message}")
            if isinstance(message, str) and '"exit"' in message:
                raise SystemExit(f"LunaConn exit frame: {message}")

    return _inner()


async def capture(base_ws: str, cookie: str, server_id: int, save: str) -> None:
    url = f"{base_ws}/ws/servers/{server_id}/lunaconn"
    kwargs = {"open_timeout": 15, "close_timeout": 5, "max_size": 16 * 1024 * 1024}
    try:
        conn = websockets.connect(url, additional_headers={"Cookie": cookie}, **kwargs)
    except TypeError:  # websockets < 14
        conn = websockets.connect(url, extra_headers={"Cookie": cookie}, **kwargs)
    async with conn as ws:
        frame = await asyncio.wait_for(recv_frame(ws), timeout=45)
        if len(frame) < 10:
            raise SystemExit("short LunaConn frame")
        fmt = frame[1]
        x = int.from_bytes(frame[2:4], "little")
        y = int.from_bytes(frame[4:6], "little")
        w = int.from_bytes(frame[6:8], "little")
        h = int.from_bytes(frame[8:10], "little")
        payload = frame[10:]
        print(f"frame: fmt={fmt} pos=({x},{y}) size={w}x{h} bytes={len(payload)}")
        if Image is not None:
            image = Image.open(io.BytesIO(payload)).convert("RGB")
            image.save(save)
            print(f"saved: {save} ({image.size[0]}x{image.size[1]})")
        await ws.send(json.dumps({"type": "mouse", "action": "move", "x": w // 2, "y": h // 2}))
        await ws.send(json.dumps({"type": "refresh"}))
        try:
            await asyncio.wait_for(ws.recv(), timeout=5)
            print("input/frame follow-up: ok")
        except asyncio.TimeoutError:
            print("input/frame follow-up: no frame within 5s (static desktop is fine)")


def main() -> int:
    parser = argparse.ArgumentParser(description="LunaConn real-target smoke test")
    parser.add_argument("--base", default="http://127.0.0.1:8899")
    parser.add_argument("--host", required=True, help="RDP target host/IP")
    parser.add_argument("--port", type=int, default=3389)
    parser.add_argument("--user", default="Administrator")
    parser.add_argument("--password", required=True)
    parser.add_argument("--domain", default="")
    parser.add_argument("--admin-user", default="admin")
    parser.add_argument("--admin-password", default="admin-pass-123")
    parser.add_argument("--master-password", default="master-pass-456")
    parser.add_argument("--server-id", type=int, default=None, help="reuse an existing instance")
    parser.add_argument("--peer-node-id", default="", help="LunaConn agent node_id (enables LCHP tunnel)")
    parser.add_argument("--peer-endpoint", default="", help="LunaConn agent host:port (default <host>:17890)")
    parser.add_argument("--peer-psk", default="", help="LCHP PSK; required with --peer-node-id")
    parser.add_argument("--save", default="work/vm/real-rdp.png")
    args = parser.parse_args()

    client = Client(args.base)
    code, body = client.req("POST", "/api/auth/login",
                            {"username": args.admin_user, "password": args.admin_password})
    if code != 200:
        raise SystemExit(f"login failed: HTTP {code} {body}")
    cookie = client.cookie()
    if not cookie:
        raise SystemExit("no ld_token cookie")

    code, status = client.req("GET", "/api/setup/status")
    if status.get("vault_initialized") and not status.get("vault_unlocked"):
        code, body = client.req("POST", "/api/vault/unlock",
                                {"master_password": args.master_password})
        if code != 200:
            raise SystemExit(f"vault unlock failed: HTTP {code} {body}")

    created = False
    server_id = args.server_id
    if server_id is None:
        code, server = client.req(
            "POST",
            "/api/servers",
            {
                "name": f"lunaconn-real-{int(time.time())}",
                "host": args.host,
                "port": args.port,
                "kind": "windows",
                "rdp_username": args.user,
                "rdp_domain": args.domain,
                "password": args.password,
                "rdp_width": 1280,
                "rdp_height": 800,
                "rdp_ignore_cert": True,
            },
        )
        if code != 200:
            raise SystemExit(f"create server failed: HTTP {code} {server}")
        server_id = server["id"]
        created = True

    if args.peer_node_id:
        if not args.peer_psk:
            raise SystemExit("--peer-node-id requires --peer-psk")
        endpoint = args.peer_endpoint or f"{args.host}:17890"
        code, peer = client.req(
            "POST",
            "/api/lunaconn/peers",
            {
                "node_id": args.peer_node_id,
                "name": args.peer_node_id[:8],
                "endpoints": [endpoint],
                "transports": ["udp", "tcp"],
                "psk": args.peer_psk,
                "services": ["control", "status", "ssh", "rdp", "file"],
                "retry_interval": 10,
                "enabled": True,
                "server_id": server_id,
            },
        )
        if code != 200:
            raise SystemExit(f"create LunaConn peer failed: HTTP {code} {peer}")
        print(f"peer: {peer.get('node_id')} -> {endpoint}")
        for _ in range(20):
            code, status = client.req("GET", "/api/lunaconn/status")
            if code == 200 and any(
                p.get("node_id") == args.peer_node_id and p.get("state") == "connected"
                for p in status.get("peers", [])
            ):
                break
            time.sleep(0.5)
        else:
            print("warning: LunaConn peer not connected yet; RDP test may fail")

    try:
        code, result = client.req("POST", f"/api/servers/{server_id}/test", {})
        print(f"test: HTTP {code} {result}")
        if code != 200 or not result or not result.get("ok"):
            return 2
        base_ws = args.base.replace("https://", "wss://").replace("http://", "ws://")
        asyncio.run(capture(base_ws, cookie, server_id, args.save))
        return 0
    finally:
        if created:
            client.req("DELETE", f"/api/servers/{server_id}")
            print("temporary instance removed")


if __name__ == "__main__":
    raise SystemExit(main())
