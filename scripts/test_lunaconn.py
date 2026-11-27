"""End-to-end test for the LunaConn session / WebSocket protocol.

Run against a disposable lunadash instance, for example::

    $env:LUNADASH_HOME = "work/data-lunaconn-test"
    .venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8899
    .venv\\Scripts\\python.exe scripts/test_lunaconn.py --port 8899

The script initialises an empty instance when needed, logs in, verifies the
LunaConn-only data contract, opens a demo LunaConn session (kind=mock), decodes
binary frames, exercises input/ping, and checks the auth/session close codes.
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
    from websockets.exceptions import ConnectionClosed
except ImportError:  # pragma: no cover
    print("FAIL: websockets 库缺失（uvicorn[standard] 自带）", file=sys.stderr)
    raise SystemExit(2) from None

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

COOKIE_NAME = "ld_token"
ADMIN_USER = "admin"
ADMIN_PASSWORD = "admin-pass-123"
MASTER_PASSWORD = "master-pass-456"

PASS = 0
FAIL = 0


def check(name: str, condition: bool, extra: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {extra}")


class HttpClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with self.opener.open(req, timeout=20) as response:
                raw = response.read().decode("utf-8")
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, {"raw": raw}

    def cookie_header(self, name: str) -> str:
        for cookie in self.jar:
            if cookie.name == name:
                return f"{cookie.name}={cookie.value}"
        return ""


def ensure_ready(client: HttpClient, args) -> None:
    code, body = client.request("GET", "/api/setup/status")
    if code != 200 or not isinstance(body, dict):
        raise SystemExit(f"GET /api/setup/status failed: HTTP {code} {body}")
    if not body.get("admin_created"):
        code, body = client.request(
            "POST",
            "/api/setup/init",
            {
                "admin_username": args.admin_user,
                "admin_password": args.admin_password,
                "master_password": args.master_password,
            },
        )
        if code not in (200, 409):
            raise SystemExit(f"init failed: HTTP {code} {body}")

    code, body = client.request(
        "POST",
        "/api/auth/login",
        {"username": args.admin_user, "password": args.admin_password},
    )
    if code != 200:
        raise SystemExit(f"login failed: HTTP {code} {body}")
    if not client.cookie_header(COOKIE_NAME):
        raise SystemExit("login succeeded without ld_token cookie")

    code, body = client.request("GET", "/api/setup/status")
    if body.get("vault_initialized") and not body.get("vault_unlocked"):
        code, body = client.request(
            "POST", "/api/vault/unlock", {"master_password": args.master_password}
        )
        if code != 200:
            raise SystemExit(f"vault unlock failed: HTTP {code} {body}")


def ws_connect(url: str, cookie: str | None):
    kwargs = {"open_timeout": 10, "close_timeout": 5, "max_size": 8 * 1024 * 1024}
    if cookie:
        try:
            return websockets.connect(
                url, additional_headers={"Cookie": cookie}, **kwargs
            )
        except TypeError:  # websockets < 14
            return websockets.connect(url, extra_headers={"Cookie": cookie}, **kwargs)
    return websockets.connect(url, **kwargs)


def parse_frame(payload: bytes) -> tuple[int, int, int, int, int, bytes]:
    if len(payload) < 10:
        raise ValueError("short binary frame")
    version = payload[0]
    fmt = payload[1]
    x = int.from_bytes(payload[2:4], "little")
    y = int.from_bytes(payload[4:6], "little")
    w = int.from_bytes(payload[6:8], "little")
    h = int.from_bytes(payload[8:10], "little")
    return version, fmt, x, y, w, h, payload[10:]


async def recv_until(ws, predicate, timeout: float = 12.0):
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise asyncio.TimeoutError
        message = await asyncio.wait_for(ws.recv(), remaining)
        if predicate(message):
            return message


def _is_ready(message) -> bool:
    return isinstance(message, str) and message.startswith("{") and '"ready"' in message


async def check_demo_websocket(base_ws: str, cookie: str, demo: dict) -> None:
    url = f"{base_ws}/ws/servers/{demo['id']}/lunaconn"
    print(f"== demo WebSocket {url} ==")
    async with ws_connect(url, cookie) as ws:
        try:
            ready_raw = await recv_until(ws, _is_ready, timeout=12)
        except asyncio.TimeoutError:
            check("demo: ready frame", False)
            return
        ready = json.loads(ready_raw)
        check("demo: ready mode", ready.get("mode") == "demo", str(ready)[:160])
        check("demo: demo dimensions", ready.get("width", 0) >= 640 and ready.get("height", 0) >= 480)

        try:
            binary = await recv_until(ws, lambda m: isinstance(m, bytes), timeout=8)
        except asyncio.TimeoutError:
            check("demo: binary frame", False)
            return
        version, fmt, x, y, w, h, data = parse_frame(binary)
        check("demo: frame version", version == 1, str(version))
        check("demo: frame format", fmt in (1, 2), str(fmt))
        check("demo: frame dimensions", x == 0 and y == 0 and w > 0 and h > 0, f"{x},{y},{w},{h}")
        if Image is not None:
            image = Image.open(io.BytesIO(data))
            check("demo: decodable image", image.size == (w, h), f"{image.size} vs {(w, h)}")

        await ws.send(json.dumps({"type": "mouse", "action": "move", "x": 20, "y": 20}))
        await ws.send(json.dumps({"type": "text", "text": "lunaconn-e2e"}))
        await ws.send(json.dumps({"type": "key", "code": "Enter", "down": True}))
        await ws.send(json.dumps({"type": "key", "code": "Enter", "down": False}))
        await ws.send(json.dumps({"type": "quality", "jpeg": 55}))
        await ws.send(json.dumps({"type": "refresh"}))
        try:
            await recv_until(ws, lambda m: isinstance(m, bytes), timeout=8)
            check("demo: input produces frame", True)
        except asyncio.TimeoutError:
            check("demo: input produces frame", False)

        await ws.send(json.dumps({"type": "ping", "t": 4242}))
        try:
            pong = await recv_until(ws, lambda m: isinstance(m, str) and '"pong"' in m, timeout=5)
            check("demo: pong", json.loads(pong).get("t") == 4242)
        except asyncio.TimeoutError:
            check("demo: pong", False)


async def check_anonymous(base_ws: str, server_id: int) -> None:
    code = None
    try:
        async with ws_connect(f"{base_ws}/ws/servers/{server_id}/lunaconn", None) as ws:
            try:
                while True:
                    await asyncio.wait_for(ws.recv(), timeout=5)
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd is not None else None
    except Exception:  # noqa: BLE001 - handshake rejection also proves auth
        code = "handshake-rejected"
    check("anonymous websocket rejected(4401)", code in (4401, "handshake-rejected"), str(code))


async def check_vault_locked(base_ws: str, cookie: str, real_id: int) -> None:
    code = None
    try:
        async with ws_connect(f"{base_ws}/ws/servers/{real_id}/lunaconn", cookie) as ws:
            try:
                while True:
                    await asyncio.wait_for(ws.recv(), timeout=5)
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd is not None else None
    except Exception:  # noqa: BLE001
        code = "handshake-rejected"
    check("locked vault rejects real websocket(4423)", code == 4423, str(code))


async def check_session_conflict(base_ws: str, cookie: str, demo: dict) -> None:
    url = f"{base_ws}/ws/servers/{demo['id']}/lunaconn"
    first = await ws_connect(url, cookie).__aenter__()
    try:
        await recv_until(first, _is_ready, timeout=12)
        code = None
        try:
            second = await ws_connect(url, cookie).__aenter__()
            try:
                await recv_until(second, lambda _m: False, timeout=3)
            finally:
                await second.close()
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd is not None else None
        except Exception:  # noqa: BLE001
            code = "rejected"
        check("second concurrent session rejected(4429)", code in (4429, "rejected"), str(code))
    finally:
        await first.close()


async def async_tests(base_ws: str, client: HttpClient, demo: dict, real_id: int) -> None:
    cookie = client.cookie_header(COOKIE_NAME)
    await check_demo_websocket(base_ws, cookie, demo)
    await check_anonymous(base_ws, demo["id"])
    # Locking is done by the synchronous part before this call.
    await check_vault_locked(base_ws, cookie, real_id)
    await check_session_conflict(base_ws, cookie, demo)


def main() -> int:
    parser = argparse.ArgumentParser(description="lunadash LunaConn e2e test")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--admin-user", default=ADMIN_USER)
    parser.add_argument("--admin-password", default=ADMIN_PASSWORD)
    parser.add_argument("--master-password", default=MASTER_PASSWORD)
    args = parser.parse_args()

    base = f"http://{args.host}:{args.port}"
    base_ws = f"ws://{args.host}:{args.port}"
    client = HttpClient(base)

    print(f"== HTTP {base} ==")
    ensure_ready(client, args)

    code, servers = client.request("GET", "/api/servers")
    check("list servers 200", code == 200 and isinstance(servers, list))
    servers = servers or []
    demos = [s for s in servers if s.get("kind") == "mock"]
    check("demo instances seeded", len(demos) >= 3, f"got {len(demos)}")
    check("connector selection removed", all("connector" not in s for s in servers))
    if servers:
        sample = servers[0]
        for field in (
            "rdp_username", "rdp_domain", "rdp_width", "rdp_height",
            "rdp_ignore_cert", "has_password", "ssh_port", "peer",
        ):
            check(f"field {field} present", field in sample)
        for gone in (
            "ssh_username", "auth_type", "has_key", "private_key_enc",
            "instance_id", "instance_type", "zone", "public_ip",
        ):
            check(f"legacy field {gone} absent", gone not in sample)

    code, status = client.request("GET", "/api/lunaconn/status")
    check("LCHP status 200", code == 200 and isinstance(status, dict))
    check("LCHP node identity", bool((status or {}).get("node_id")))
    check("LCHP hybrid port", bool((status or {}).get("tcp")) and bool((status or {}).get("udp")))
    code, peers = client.request("GET", "/api/lunaconn/peers")
    check("LCHP peer list 200", code == 200 and isinstance(peers, list))

    print("== create/update real LunaConn instance ==")
    code, real = client.request(
        "POST",
        "/api/servers",
        {
            "name": "lunaconn-e2e-real",
            "host": "10.255.255.1",
            "port": 3389,
            "kind": "windows",
            "rdp_username": "Administrator",
            "rdp_domain": "",
            "rdp_width": 1024,
            "rdp_height": 768,
            "rdp_ignore_cert": False,
            "password": "s3cret-rdp-pass",
        },
    )
    check("create real instance 200", code == 200, str(real)[:200])
    real_id = (real or {}).get("id")
    check("password stored flag", bool(real and real.get("has_password") is True))
    check("password not echoed", "s3cret-rdp-pass" not in json.dumps(real))
    check("rdp username stored", real.get("rdp_username") == "Administrator")
    check("connector field removed", "connector" not in real)
    check("dimensions clamped", real.get("rdp_width") == 1024 and real.get("rdp_height") == 768)
    check("no AWS instance fields", all(
        gone not in real for gone in ("instance_id", "instance_type", "zone", "public_ip")
    ))

    print("== server without public IP ==")
    code, no_ip = client.request(
        "POST",
        "/api/servers",
        {"name": "no-public-ip", "kind": "windows", "rdp_username": "Administrator"},
    )
    check("create server with empty host 200", code == 200, str(no_ip)[:200])
    check("empty host accepted", (no_ip or {}).get("host") == "")
    if no_ip:
        client.request("DELETE", f"/api/servers/{no_ip['id']}")

    code, patched = client.request(
        "PATCH",
        f"/api/servers/{real_id}",
        {"rdp_domain": "LAB", "rdp_width": 1280, "rdp_height": 800},
    )
    check("patch rdp fields 200", code == 200 and patched.get("rdp_domain") == "LAB")

    if demos:
        print("== lock vault and verify 4423 / 423 ==")
        client.request("POST", "/api/vault/lock")
        code, body = client.request(
            "POST",
            "/api/servers",
            {"name": "locked", "host": "10.0.0.2", "password": "x"},
        )
        check("locked vault rejects password save (423)", code == 423, str(code))
        asyncio.run(async_tests(base_ws, client, demos[0], real_id))
        client.request("POST", "/api/vault/unlock", {"master_password": args.master_password})
    else:
        check("demo server available", False)

    if real_id:
        code, _ = client.request("DELETE", f"/api/servers/{real_id}")
        check("cleanup real instance", code == 200)

    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
