"""E2E smoke test for M0 (no external deps; stdlib urllib + cookiejar)."""
from __future__ import annotations

import json
import os
import time
import urllib.request
import http.cookiejar

BASE = os.environ.get("LUNADASH_E2E_BASE", "http://127.0.0.1:8818")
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

    def req(self, method: str, path: str, body=None) -> tuple[int, dict | None]:
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(BASE + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(r, timeout=10) as resp:
                raw = resp.read().decode()
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except json.JSONDecodeError:
                return e.code, {"raw": raw}


def main() -> None:
    admin = Client()

    print("== setup ==")
    code, body = admin.req("GET", "/api/setup/status")
    check("setup/status 200", code == 200)

    code, body = admin.req("POST", "/api/setup/init", {
        "admin_username": "admin", "admin_password": "admin-pass-123",
        "master_password": "master-pass-456",
    })
    check("setup/init 200", code == 200, str(body))

    print("== auth ==")
    code, body = admin.req("POST", "/api/auth/login",
                           {"username": "admin", "password": "admin-pass-123"})
    check("login 200", code == 200, str(body))
    check("login role admin", body and body["role"] == "admin")

    code, body = admin.req("GET", "/api/auth/me")
    check("me ok", code == 200 and body["username"] == "admin")

    print("== dashboard (admin, all 3 mock) ==", flush=True)
    # wait until mock agent has pushed samples (tick every 2s)
    servers = []
    for _ in range(15):
        time.sleep(1.2)
        code, body = admin.req("GET", "/api/dashboard?series=1")
        if code == 200:
            servers = body.get("servers", [])
            if len(servers) == 3 and all(s.get("online") for s in servers):
                break
    check("dashboard 200", code == 200)
    servers = (body or {}).get("servers", [])
    check("3 mock servers", len(servers) == 3, f"got {len(servers)}")
    if servers:
        s0 = servers[0]
        check("server online", s0.get("online") is True, str(s0.get("online")))
        check("has latest cpu", "cpu" in (s0.get("latest") or {}), str(s0.get("latest")))
        check("has spark cpu series", len((s0.get("spark") or {}).get("cpu", [])) > 0)

    code, body = admin.req("GET", "/api/servers")
    check("admin list servers 200", code == 200 and len(body or []) == 3)

    print("== users & grants ==")
    code, body = admin.req("POST", "/api/users", {
        "username": "ops1", "password": "ops-pass-123", "role": "operator",
        "server_ids": [1],  # grant only server id 1
    })
    check("create operator 200", code == 200, str(body))
    ops_id = (body or {}).get("id")

    operator = Client()
    code, body = operator.req("POST", "/api/auth/login",
                              {"username": "ops1", "password": "ops-pass-123"})
    check("operator login 200", code == 200)
    check("operator role", body and body["role"] == "operator")

    code, body = operator.req("GET", "/api/dashboard")
    check("operator sees only 1 server", code == 200 and len((body or {}).get("servers", [])) == 1,
          str(body))
    code, body = operator.req("GET", "/api/servers")
    check("operator forbidden from /api/servers", code == 403, str(code))
    code, body = operator.req("GET", "/api/users")
    check("operator forbidden from /api/users", code == 403, str(code))

    print("== metrics for granted & denied server ==")
    code, body = operator.req("GET", "/api/servers/1/metrics?window=60")
    check("operator metrics on granted server 200", code == 200)
    code, body = operator.req("GET", "/api/servers/2/metrics?window=60")
    check("operator metrics on denied server 403", code == 403, str(code))

    print("== server CRUD (admin) ==")
    code, body = admin.req("POST", "/api/servers", {
        "name": "extra-mock", "host": "10.0.0.9", "port": 3389,
        "kind": "mock", "group": "demo", "connector": "webrdp", "allowed_user_ids": [ops_id],
    })
    check("create server 200", code == 200, str(body))
    new_id = (body or {}).get("id")
    code, body = admin.req("PATCH", f"/api/servers/{new_id}", {"group": "renamed"})
    check("patch server 200", code == 200 and body["group"] == "renamed")
    code, body = admin.req("POST", f"/api/servers/{new_id}/test")
    check("test mock server ok", code == 200 and body["ok"] is True)
    code, body = admin.req("DELETE", f"/api/servers/{new_id}")
    check("delete server 200", code == 200)

    print("== vault ==")
    code, body = admin.req("POST", "/api/vault/lock")
    check("vault lock ok", code == 200)
    code, body = admin.req("POST", "/api/vault/unlock", {"master_password": "wrong"})
    check("unlock wrong password 401", code == 401)
    code, body = admin.req("POST", "/api/vault/unlock", {"master_password": "master-pass-456"})
    check("unlock correct password ok", code == 200)

    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
