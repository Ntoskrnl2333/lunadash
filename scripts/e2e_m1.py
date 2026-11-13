"""M1 e2e: instance fields, encrypted SSH credentials, mock WebSocket terminal.

Assumes the panel is already serving at BASE (default http://127.0.0.1:8818).
Run after a fresh data dir if possible; if the system is already initialized,
login uses the credentials below.
"""
from __future__ import annotations

import asyncio
import http.cookiejar
import json
import re
import os
import time
import urllib.request

BASE = os.environ.get("LUNADASH_E2E_BASE", "http://127.0.0.1:8818")
WS_BASE = BASE.replace("https://", "wss://").replace("http://", "ws://")
ADMIN_USER = "admin"
ADMIN_PASS = "admin-pass-123"
MASTER_PASS = "master-pass-456"

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {extra}")


class Client:
    def __init__(self) -> None:
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def req(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(BASE + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(r, timeout=15) as resp:
                raw = resp.read().decode()
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except json.JSONDecodeError:
                return e.code, {"raw": raw}

    def cookie(self, name: str) -> str | None:
        for c in self.jar:
            if c.name == name:
                return c.value
        return None


def ensure_initialized(admin: Client) -> None:
    code, body = admin.req("GET", "/api/setup/status")
    if not body["admin_created"]:
        code, body = admin.req("POST", "/api/setup/init", {
            "admin_username": ADMIN_USER,
            "admin_password": ADMIN_PASS,
            "master_password": MASTER_PASS,
        })
        assert code == 200, f"init failed: {body}"
    code, body = admin.req("POST", "/api/auth/login",
                           {"username": ADMIN_USER, "password": ADMIN_PASS})
    assert code == 200, f"login failed: {body}"
    # unlock vault if needed
    code, body = admin.req("GET", "/api/setup/status")
    if body["vault_initialized"] and not body["vault_unlocked"]:
        code, body = admin.req("POST", "/api/vault/unlock",
                               {"master_password": MASTER_PASS})
        assert code == 200, f"unlock failed: {body}"


async def ws_terminal_test(admin: Client, servers: list[dict]) -> None:
    import websockets

    mock = next((s for s in servers if s["connector"] == "mock"), None)
    if mock is None:
        check("ws: found a mock server", False, "no mock server")
        return
    token = admin.cookie("ld_token")
    check("ws: login cookie present", bool(token))
    if not token:
        return

    uri = f"{WS_BASE}/ws/servers/{mock['id']}/terminal"
    async with websockets.connect(uri, additional_headers={"Cookie": f"ld_token={token}"},
                                  open_timeout=10) as ws:
        # first frame: ready control frame
        first = await asyncio.wait_for(ws.recv(), timeout=5)
        try:
            ready = json.loads(first)
        except json.JSONDecodeError:
            ready = None
        check("ws: ready frame", bool(ready) and ready.get("type") == "ready", str(first)[:120])

        await ws.send(json.dumps({"type": "resize", "cols": 120, "rows": 30}))
        await ws.send(json.dumps({"type": "data", "data": "ls\r"}))
        buf = ""
        deadline = time.time() + 6
        while time.time() < deadline:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=1.5)
            except asyncio.TimeoutError:
                break
            if isinstance(msg, bytes):
                msg = msg.decode("utf-8", "replace")
            try:
                ctl = json.loads(msg)
                if isinstance(ctl, dict) and ctl.get("type") in ("error", "exit"):
                    break
            except json.JSONDecodeError:
                buf += msg
        check("ws: echoes input / shows listing", "ls" in buf, repr(buf[:200]))

        await ws.send(json.dumps({"type": "data", "data": "echo m1-terminal-ok\r"}))
        buf2 = ""
        deadline = time.time() + 6
        while time.time() < deadline:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=1.5)
            except asyncio.TimeoutError:
                break
            if isinstance(msg, bytes):
                msg = msg.decode("utf-8", "replace")
            try:
                ctl = json.loads(msg)
                if isinstance(ctl, dict) and ctl.get("type") in ("error", "exit"):
                    break
            except json.JSONDecodeError:
                buf2 += msg
        check("ws: echo command output", "m1-terminal-ok" in buf2, repr(buf2[:200]))

        await ws.send(json.dumps({"type": "data", "data": "exit\r"}))
        closed = False
        for _ in range(6):
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=1.5)
            except asyncio.TimeoutError:
                break
            except Exception:
                closed = True
                break
            if isinstance(msg, str) and '"exit"' in msg:
                closed = True
                break
        check("ws: exit closes session", closed)


async def main() -> None:
    admin = Client()
    ensure_initialized(admin)

    print("== instance fields ==")
    code, servers = admin.req("GET", "/api/servers")
    check("list servers 200", code == 200)
    servers = servers or []
    check("3+ mock instances seeded", len(servers) >= 3, f"got {len(servers)}")
    if servers:
        s = servers[0]
        for field in ("instance_id", "instance_type", "zone", "public_ip",
                      "ssh_username", "auth_type", "has_password", "has_key"):
            check(f"field {field} present", field in s)
        check("instance id format", bool(re.fullmatch(r"i-[0-9a-f]{16}", s["instance_id"])),
              str(s.get("instance_id")))
        check("instance types differ", len({x["instance_type"] for x in servers}) >= 2)

    print("== credential vault integration ==")
    code, body = admin.req("POST", "/api/servers", {
        "name": "ssh-demo", "host": "10.1.2.3", "port": 22, "kind": "linux",
        "group": "demo", "connector": "ssh", "instance_type": "t3.small",
        "zone": "ap-northeast-1a", "auth_type": "password",
        "username": "deploy", "password": "s3cret-pass",
    })
    check("create ssh server 200", code == 200, str(body))
    ssh_id = (body or {}).get("id")
    check("has_password true", body and body.get("has_password") is True)
    check("password not echoed", "s3cret-pass" not in json.dumps(body))
    code, body = admin.req("GET", "/api/servers")
    check("ssh_username stored", any(x["id"] == ssh_id and x["ssh_username"] == "deploy"
                                     for x in body or []))

    print("== vault lock gate ==")
    admin.req("POST", "/api/vault/lock")
    code, body = admin.req("POST", "/api/servers", {
        "name": "ssh-locked", "host": "10.1.2.4", "port": 22, "kind": "linux",
        "connector": "ssh", "username": "root", "password": "x-pass-123",
    })
    check("locked vault rejects credential save (423)", code == 423, str(code))
    code, body = admin.req("POST", "/api/vault/unlock", {"master_password": MASTER_PASS})
    check("unlock again", code == 200)

    print("== cleanup ssh-demo ==")
    code, body = admin.req("DELETE", f"/api/servers/{ssh_id}")
    check("delete ssh-demo 200", code == 200)

    print("== mock terminal over WebSocket ==")
    code, servers = admin.req("GET", "/api/servers")
    await ws_terminal_test(admin, servers or [])

    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
