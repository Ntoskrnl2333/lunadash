"""End-to-end test for the interactive terminal WebSocket (mock connector).

The script is self-contained against an already running lunadash instance:

1. ``GET /api/setup/status`` and, when the instance is pristine,
   ``POST /api/setup/init`` (a 409 is fine: someone else already initialized it).
2. Log in through ``/api/auth/login`` and reuse the ``ld_token`` cookie.
3. Pick a mock server (connector == "mock") or the one given via ``--server-id``.
4. Open ``/ws/servers/{id}/terminal``, drive the mock shell with
   ``ls\\r`` / ``echo hi\\r`` / ``exit\\r`` and assert echo, output, prompt and
   the close frame; also check that an anonymous socket is rejected with 4401.

The server under test must be running already. To use a throw-away instance:

    $env:LUNADASH_HOME = "data-teamtest"
    .venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8899
    .venv\\Scripts\\python.exe scripts/test_terminal.py --port 8899

Against the shared instance (defaults to port 8818):

    .venv\\Scripts\\python.exe scripts/test_terminal.py

Exit code is 0 only when every check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import http.cookiejar
import json
import re
import sys
import time
import urllib.error
import urllib.request

try:
    import websockets
    from websockets.exceptions import ConnectionClosed
except ImportError:  # pragma: no cover - dependency is part of uvicorn[standard]
    print("FAIL: 缺少 websockets 库（uvicorn[standard] 通常已自带）", file=sys.stderr)
    raise SystemExit(2) from None

COOKIE_NAME = "ld_token"
PROMPT_RE = re.compile(r"root@[^\s:]+:[^\s#]*# ")

DEFAULT_ADMIN_USER = "admin"
DEFAULT_ADMIN_PASSWORD = "admin-pass-123"
DEFAULT_MASTER_PASSWORD = "master-pass-456"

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


# --------------------------------------------------------------------------- #
# HTTP helpers (stdlib only, keeps the script dependency-light)
# --------------------------------------------------------------------------- #


class HttpClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def request(
        self, method: str, path: str, body: dict | None = None
    ) -> tuple[int, dict | list | None]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with self.opener.open(request, timeout=10) as response:
                raw = response.read().decode("utf-8")
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, {"raw": raw}
        except urllib.error.URLError as exc:
            raise SystemExit(
                f"无法连接 {self.base_url}（{exc.reason}）；请先启动服务，"
                f"例如：.venv\\Scripts\\python.exe -m uvicorn app.main:app "
                f"--host 127.0.0.1 --port {self.base_url.rsplit(':', 1)[-1]}"
            ) from exc

    def cookie_header(self, name: str) -> str:
        for cookie in self.jar:
            if cookie.name == name:
                return f"{cookie.name}={cookie.value}"
        return ""


def ensure_initialized(
    client: HttpClient, admin_user: str, admin_password: str, master_password: str
) -> None:
    code, body = client.request("GET", "/api/setup/status")
    if code != 200 or not isinstance(body, dict):
        raise SystemExit(f"GET /api/setup/status 失败: HTTP {code} {body}")
    if body.get("admin_created"):
        print("  ok  setup 已初始化（跳过 init）")
        return

    code, body = client.request(
        "POST",
        "/api/setup/init",
        {
            "admin_username": admin_user,
            "admin_password": admin_password,
            "master_password": master_password,
        },
    )
    if code not in (200, 409):
        raise SystemExit(f"POST /api/setup/init 失败: HTTP {code} {body}")
    print("  ok  setup/init 完成")


def login(client: HttpClient, admin_user: str, admin_password: str) -> str:
    code, body = client.request(
        "POST", "/api/auth/login", {"username": admin_user, "password": admin_password}
    )
    if code != 200:
        raise SystemExit(
            f"登录失败: HTTP {code} {body}（可用 --admin-user/--admin-password 覆盖）"
        )
    cookie = client.cookie_header(COOKIE_NAME)
    if not cookie:
        raise SystemExit("登录成功但响应里没有 ld_token Cookie")
    print(f"  ok  登录成功（{admin_user}），已取得 ld_token")
    return cookie


def pick_server(client: HttpClient, server_id: int | None) -> dict:
    code, body = client.request("GET", "/api/servers")
    if code != 200 or not isinstance(body, list):
        raise SystemExit(f"GET /api/servers 失败: HTTP {code} {body}")

    if server_id is not None:
        for server in body:
            if server.get("id") == server_id:
                return server
        raise SystemExit(f"服务器 id={server_id} 不存在")

    for server in body:
        if server.get("connector") == "mock":
            return server
    for server in body:
        if server.get("kind") == "mock":
            return server
    raise SystemExit("没有可用的 mock 服务器；请先初始化（种入 3 台 mock 节点）")


# --------------------------------------------------------------------------- #
# WebSocket helpers
# --------------------------------------------------------------------------- #


def ws_connect(url: str, cookie: str | None):
    """Connect, passing the auth cookie as a raw header across websockets versions."""
    kwargs: dict = {"open_timeout": 10, "close_timeout": 5}
    if cookie:
        try:
            return websockets.connect(
                url, additional_headers={"Cookie": cookie}, **kwargs
            )
        except TypeError:  # websockets < 14 uses extra_headers
            return websockets.connect(url, extra_headers={"Cookie": cookie}, **kwargs)
    return websockets.connect(url, **kwargs)


class TerminalSession:
    """Accumulates terminal output and control frames from the server."""

    def __init__(self, ws) -> None:
        self.ws = ws
        self.output = ""
        self.events: list[dict] = []
        self.ready_mode: str | None = None
        self.close_code: int | None = None

    def feed(self, raw) -> None:
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        if text.startswith("{"):
            try:
                message = json.loads(text)
            except json.JSONDecodeError:
                message = None
            if isinstance(message, dict) and "type" in message:
                self.events.append(message)
                if message.get("type") == "ready":
                    self.ready_mode = message.get("mode")
                return
        self.output += text

    @property
    def prompts(self) -> int:
        return len(PROMPT_RE.findall(self.output))

    def has_event(self, kind: str) -> bool:
        return any(event.get("type") == kind for event in self.events)

    def event(self, kind: str) -> dict:
        return next((e for e in self.events if e.get("type") == kind), {})

    async def recv_until(self, predicate, timeout: float = 8.0) -> None:
        deadline = time.monotonic() + timeout
        while not predicate(self):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError("等待服务器输出超时")
            try:
                raw = await asyncio.wait_for(self.ws.recv(), remaining)
            except ConnectionClosed as exc:
                if exc.rcvd is not None:
                    self.close_code = exc.rcvd.code
                elif exc.sent is not None:
                    self.close_code = exc.sent.code
                else:
                    self.close_code = 1006
                raise
            self.feed(raw)


async def drain_until_closed(session: TerminalSession, timeout: float = 5.0) -> None:
    try:
        await session.recv_until(lambda _session: False, timeout=timeout)
    except (ConnectionClosed, asyncio.TimeoutError):
        pass


async def run_authenticated_checks(port: int, cookie: str, server: dict) -> None:
    url = f"ws://127.0.0.1:{port}/ws/servers/{server['id']}/terminal"
    print(f"== websocket: {url} (server={server.get('name')!r}) ==")

    async with ws_connect(url, cookie) as ws:
        session = TerminalSession(ws)
        try:
            await session.recv_until(
                lambda s: s.ready_mode is not None and s.prompts >= 1
            )
        except asyncio.TimeoutError:
            check("收到 ready 帧与初始 prompt", False, repr(session.output[-200:]))
            return

        check("首帧 ready mode=mock", session.ready_mode == "mock", str(session.events))
        check(
            "欢迎行",
            "lunadash mock shell (connector=mock)" in session.output,
            repr(session.output[:200]),
        )
        check("初始 prompt 形如 root@<name>:~#", session.prompts >= 1, repr(session.output[-100:]))

        # --- ls ----------------------------------------------------------- #
        base = session.prompts
        await ws.send("ls\r")
        try:
            await session.recv_until(lambda s: s.prompts > base)
        except asyncio.TimeoutError:
            pass
        check("ls 命令回显", "ls" in session.output)
        check(
            "ls 输出目录内容",
            any(marker in session.output for marker in ("etc", "root", "notes.txt")),
            repr(session.output[-300:]),
        )
        check("ls 后重新出现 prompt", session.prompts > base, repr(session.output[-120:]))

        # --- echo --------------------------------------------------------- #
        base = session.prompts
        await ws.send("echo hi\r")
        try:
            await session.recv_until(lambda s: s.prompts > base)
        except asyncio.TimeoutError:
            pass
        check("echo 命令回显", "echo hi" in session.output)
        check(
            "echo hi 输出",
            re.search(r"^hi\r?$", session.output, re.MULTILINE) is not None,
            repr(session.output[-200:]),
        )
        check("echo 后重新出现 prompt", session.prompts > base, repr(session.output[-120:]))

        # --- exit --------------------------------------------------------- #
        await ws.send("exit\r")
        try:
            await session.recv_until(lambda s: s.has_event("exit"), timeout=5)
        except asyncio.TimeoutError:
            pass
        check("收到 exit 控制帧", session.has_event("exit"), str(session.events))
        check("exit code=0", session.event("exit").get("code") == 0, str(session.event("exit")))

        await drain_until_closed(session)
        check("服务端以 1000 关闭", session.close_code == 1000, str(session.close_code))


async def run_anonymous_check(port: int, server_id: int) -> None:
    url = f"ws://127.0.0.1:{port}/ws/servers/{server_id}/terminal"
    code: int | str | None = None
    try:
        async with ws_connect(url, None) as ws:
            try:
                while True:
                    await asyncio.wait_for(ws.recv(), timeout=5)
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd is not None else None
    except Exception:  # noqa: BLE001 - handshake rejection also proves auth is enforced
        code = "handshake-rejected"
    check("未认证连接被拒绝(4401)", code in (4401, "handshake-rejected"), str(code))


async def run_checks(port: int, cookie: str, server: dict, skip_anonymous: bool) -> None:
    await run_authenticated_checks(port, cookie, server)
    if not skip_anonymous:
        await run_anonymous_check(port, int(server["id"]))


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="lunadash terminal WebSocket e2e test (mock connector)"
    )
    parser.add_argument("--host", default="127.0.0.1", help="面板地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8818, help="面板端口，默认 8818")
    parser.add_argument("--admin-user", default=DEFAULT_ADMIN_USER)
    parser.add_argument("--admin-password", default=DEFAULT_ADMIN_PASSWORD)
    parser.add_argument(
        "--master-password",
        default=DEFAULT_MASTER_PASSWORD,
        help="仅用于首次 setup/init；已初始化实例不需要",
    )
    parser.add_argument("--server-id", type=int, default=None, help="要连接的服务器 id")
    parser.add_argument("--cookie", default=None, help="直接复用 ld_token，跳过 setup/login")
    parser.add_argument(
        "--skip-anonymous-check", action="store_true", help="跳过未认证 4401 检查"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.cookie:
        cookie = args.cookie
        server_id = args.server_id if args.server_id is not None else 1
        server = {
            "id": server_id,
            "name": f"server-{server_id}",
            "connector": "mock",
            "kind": "mock",
        }
        print("== 使用传入的 Cookie，跳过 setup/login ==")
    else:
        base_url = f"http://{args.host}:{args.port}"
        print(f"== HTTP 准备: {base_url} ==")
        client = HttpClient(base_url)
        ensure_initialized(
            client, args.admin_user, args.admin_password, args.master_password
        )
        cookie = login(client, args.admin_user, args.admin_password)
        server = pick_server(client, args.server_id)
        print(f"  ok  选定服务器 id={server['id']} name={server.get('name')}")

    try:
        asyncio.run(
            run_checks(args.port, cookie, server, args.skip_anonymous_check)
        )
    except Exception as exc:  # noqa: BLE001 - report any transport/setup failure
        global FAIL
        FAIL += 1
        print(f"  FAIL websocket 测试异常: {exc!r}")

    print()
    if FAIL:
        print(f"RESULT: FAIL ({PASS} passed, {FAIL} failed)")
        return 1
    print(f"RESULT: PASS ({PASS} checks passed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
