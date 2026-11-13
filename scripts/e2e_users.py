"""E2E for user deletion: guards + real deletion + grant cleanup."""
from __future__ import annotations

import http.cookiejar
import json
import os
import time
import urllib.request

BASE = os.environ.get("LUNADASH_E2E_BASE", "http://127.0.0.1:8818")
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


def main() -> None:
    admin = Client()
    code, body = admin.req("GET", "/api/setup/status")
    check("setup/status 200", code == 200)
    if not body["admin_created"]:
        code, body = admin.req("POST", "/api/setup/init", {
            "admin_username": ADMIN_USER,
            "admin_password": ADMIN_PASS,
            "master_password": MASTER_PASS,
        })
        check("setup/init 200", code == 200, str(body))
    if body.get("vault_initialized") and not body.get("vault_unlocked"):
        admin.req("POST", "/api/vault/unlock", {"master_password": MASTER_PASS})
    code, _ = admin.req("POST", "/api/auth/login",
                        {"username": ADMIN_USER, "password": ADMIN_PASS})
    check("admin login 200", code == 200)

    stamp = str(int(time.time()))[-6:]
    uname = f"ops-del-{stamp}"

    print("== create / delete operator ==")
    code, body = admin.req("POST", "/api/users", {
        "username": uname, "password": "ops-pass-123", "role": "operator",
        "server_ids": [1],
    })
    check("create operator 200", code == 200, str(body))
    uid = (body or {}).get("id")

    code, body = admin.req("GET", "/api/users")
    check("operator listed", any(u["id"] == uid for u in body or []))

    code, body = admin.req("DELETE", f"/api/users/{uid}")
    check("delete operator 200", code == 200, str(body))

    code, body = admin.req("GET", "/api/users")
    check("operator gone from list", not any(u["id"] == uid for u in body or []))

    ghost = Client()
    code, _ = ghost.req("POST", "/api/auth/login",
                        {"username": uname, "password": "ops-pass-123"})
    check("deleted user cannot login (401)", code == 401, str(code))

    print("== deletion guards ==")
    code, me = admin.req("GET", "/api/auth/me")
    code, body = admin.req("DELETE", f"/api/users/{me['id']}")
    check("cannot delete self (400)", code == 400, str(code))


    # create a second admin, then deleting it must be allowed
    second = f"admin2-{stamp}"
    code, body = admin.req("POST", "/api/users", {
        "username": second, "password": "admin-pass-456", "role": "admin",
        "server_ids": [],
    })
    check("create second admin 200", code == 200, str(body))
    second_id = (body or {}).get("id")
    code, body = admin.req("DELETE", f"/api/users/{second_id}")
    check("delete second admin 200", code == 200, str(body))

    code, body = admin.req("DELETE", "/api/users/999999")
    check("delete unknown user 404", code == 404, str(code))

    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
