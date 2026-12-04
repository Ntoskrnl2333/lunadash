"""Regression tests for the security fixes (stdlib only).

Run against an isolated panel, e.g.::

    LUNADASH_E2E_BASE=http://127.0.0.1:8899 \\
      .venv/Scripts/python.exe scripts/test_security_fixes.py

The instance must already be initialised (scripts/e2e_smoke.py does that) with
the same admin/master passwords. The throttling checks run last because they
consume the per-IP budget of the test client.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import http.cookiejar

BASE = os.environ.get("LUNADASH_E2E_BASE", "http://127.0.0.1:8818")
ADMIN_USER = os.environ.get("LUNADASH_E2E_ADMIN", "admin")
ADMIN_PASS = os.environ.get("LUNADASH_E2E_ADMIN_PASSWORD", "admin-pass-123")
MASTER_PASS = os.environ.get("LUNADASH_E2E_MASTER", "master-pass-456")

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
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def req(self, method: str, path: str, body=None) -> tuple[int, dict | None, dict]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with self.opener.open(request, timeout=10) as resp:
                raw = resp.read().decode()
                return resp.status, (json.loads(raw) if raw else None), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            try:
                parsed = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                parsed = {"raw": raw}
            return exc.code, parsed, dict(exc.headers)

    def anon_req(self, method: str, path: str, body=None) -> tuple[int, dict | None]:
        opener = urllib.request.build_opener()
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with opener.open(request, timeout=10) as resp:
                raw = resp.read().decode()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            try:
                return exc.code, (json.loads(raw) if raw else None)
            except json.JSONDecodeError:
                return exc.code, {"raw": raw}


def main() -> None:
    admin = Client()
    code, body, _ = admin.req(
        "POST", "/api/auth/login", {"username": ADMIN_USER, "password": ADMIN_PASS}
    )
    if code != 200:
        raise SystemExit(f"cannot log in as admin: {code} {body}")
    print("== anonymous vault routes ==")
    code, _ = admin.anon_req("POST", "/api/vault/lock")
    check("anonymous vault/lock rejected", code in (401, 403), str(code))
    code, body, _ = admin.req("POST", "/api/vault/lock")
    check("admin vault/lock allowed", code == 200, str(body))
    code, body, _ = admin.req("POST", "/api/vault/unlock", {"master_password": "wrong"})
    check("wrong master password 401", code == 401, str(code))
    code, body, _ = admin.req("POST", "/api/vault/unlock", {"master_password": MASTER_PASS})
    check("correct master password 200", code == 200, str(body))

    print("== documentation endpoints ==")
    for path in ("/docs", "/redoc", "/openapi.json"):
        code, _ = admin.anon_req("GET", path)
        check(f"{path} disabled", code == 404, str(code))

    print("== response headers ==")
    code, _, headers = admin.req("GET", "/api/health")
    check("no-sniff header", headers.get("x-content-type-options") == "nosniff", str(headers))
    check("frame-deny header", headers.get("x-frame-options") == "DENY", str(headers))

    print("== token revocation on password reset ==")
    victim = Client()
    victim_name = "rev-check"
    code, created, _ = admin.req(
        "POST", "/api/users", {"username": victim_name, "password": "rev-pass-123", "role": "operator"}
    )
    if code == 409:  # left over from an earlier run: reset the password instead
        code, listing, _ = admin.req("GET", "/api/users")
        user_id = next((u["id"] for u in listing or [] if u["username"] == victim_name), None)
        admin.req("PATCH", f"/api/users/{user_id}", {"password": "rev-pass-123"})
    else:
        user_id = (created or {}).get("id")
    check("victim user ready", user_id is not None, str(created))

    code, body, _ = victim.req(
        "POST", "/api/auth/login", {"username": victim_name, "password": "rev-pass-123"}
    )
    check("victim login 200", code == 200, str(body))
    code, body, _ = victim.req("GET", "/api/auth/me")
    check("victim token works", code == 200, str(code))

    code, _, _ = admin.req("PATCH", f"/api/users/{user_id}", {"password": "rev-pass-456"})
    check("admin password reset 200", code == 200, str(code))
    code, _, _ = victim.req("GET", "/api/auth/me")
    check("old token rejected after reset", code == 401, str(code))

    print("== token revocation on logout ==")
    victim2 = Client()
    code, _, _ = victim2.req(
        "POST", "/api/auth/login", {"username": victim_name, "password": "rev-pass-456"}
    )
    check("re-login after reset 200", code == 200, str(code))
    code, _, _ = victim2.req("POST", "/api/auth/logout")
    check("logout 200", code == 200, str(code))
    code, _, _ = victim2.req("GET", "/api/auth/me")
    check("token rejected after logout", code == 401, str(code))
    admin.req("DELETE", f"/api/users/{user_id}")

    print("== setup is single-shot ==")
    code, body = admin.anon_req(
        "POST",
        "/api/setup/init",
        {"admin_username": "second", "admin_password": "second-pass-123", "master_password": "x" * 12},
    )
    check("second setup rejected", code == 409, f"{code} {body}")

    print("== vault unlock throttling ==")
    blocked = 0
    for _ in range(12):
        code, _ = admin.anon_req("POST", "/api/vault/unlock", {"master_password": "nope"})
        if code == 429:
            blocked += 1
    check("unlock throttled (429)", blocked >= 1, f"blocked={blocked}")

    print("== login throttling ==")
    blocked = 0
    for _ in range(32):
        code, _ = admin.anon_req(
            "POST", "/api/auth/login", {"username": "no-such-user", "password": "whatever"}
        )
        if code == 429:
            blocked += 1
    check("login throttled (429)", blocked >= 1, f"blocked={blocked}")

    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
