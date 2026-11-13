"""Interactive terminal WebSocket: real SSH sessions plus a demo mock shell.

Route: ``/ws/servers/{server_id}/terminal`` (the router has no prefix).

Wire protocol (server -> client)
--------------------------------
Control frames are JSON text, terminal output is raw text (the client feeds it
straight into xterm.js):

* ``{"type": "ready", "mode": "ssh" | "mock"}`` is always the first frame.
* ``{"type": "error", "message": "..."}`` followed by close code 1011.
* ``{"type": "exit", "code": <int>}`` right before a normal close.
* everything else is decoded UTF-8 terminal output.

Wire protocol (client -> server)
--------------------------------
``{"type": "data", "data": "<keystrokes>"}`` and
``{"type": "resize", "cols": <int>, "rows": <int>}``. The mock shell also
accepts bare text frames as keystrokes so plain test clients can drive it.

Close codes
-----------
4401 unauthenticated / expired token, 4403 server not granted to the user,
4404 unknown server, 4423 vault locked (``reason="vault_locked"``), 1011
upstream SSH failure. Authentication happens *after* ``accept()`` on purpose:
the HTTP handshake must succeed for custom close codes to reach the browser.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import posixpath
from collections.abc import Iterable

import asyncssh
from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from ..connectors.ssh import connect_server
from ..db import SessionLocal
from ..deps import COOKIE_NAME, can_access_server
from ..models import Server, User
from ..security import TokenError, decode_token, vault

logger = logging.getLogger(__name__)

router = APIRouter(tags=["terminal"])

WS_UNAUTHORIZED = 4401
WS_FORBIDDEN = 4403
WS_NOT_FOUND = 4404
WS_VAULT_LOCKED = 4423
WS_INTERNAL_ERROR = 1011

MOCK_WELCOME = "lunadash mock shell (connector=mock)\r\n"
MOCK_COMMAND_DELAY = 0.03  # seconds, makes the fake shell feel latency-y
MOCK_PROMPT_USER = "root"
MOCK_HOME = "/root"
MOCK_STAMP = "Nov 13 01:42"

MOCK_TREE: dict[str, list[str]] = {
    "/": ["bin", "etc", "home", "opt", "root", "tmp", "usr", "var"],
    "/bin": [],
    "/etc": ["hostname", "hosts", "os-release"],
    "/home": [],
    "/opt": [],
    "/root": [".bashrc", ".profile", ".ssh", "notes.txt"],
    "/root/.ssh": ["authorized_keys"],
    "/tmp": [],
    "/usr": ["bin", "lib"],
    "/usr/bin": [],
    "/usr/lib": [],
    "/var": ["log"],
    "/var/log": ["lunadash.log", "syslog"],
}

_MOCK_FILE_SIZES = {
    "/root/notes.txt": 96,
    "/root/.bashrc": 34,
    "/root/.profile": 16,
    "/root/.ssh/authorized_keys": 412,
    "/etc/hostname": 12,
    "/etc/hosts": 84,
    "/etc/os-release": 210,
    "/var/log/lunadash.log": 58,
    "/var/log/syslog": 2048,
}


def _mock_file(path: str, server_name: str) -> str | None:
    """Return fake file content for ``path`` or ``None`` when it does not exist."""
    files = {
        "/etc/hostname": f"{server_name}\n",
        "/etc/hosts": (
            "127.0.0.1   localhost\n"
            f"127.0.1.1   {server_name}\n"
            "::1         localhost ip6-localhost ip6-loopback\n"
        ),
        "/etc/os-release": (
            'NAME="LunaDash Mock Linux"\n'
            'VERSION="1.0 (mock)"\n'
            "ID=lunadash\n"
            "ID_LIKE=debian\n"
            'PRETTY_NAME="LunaDash Mock Linux 1.0 (mock)"\n'
        ),
        "/root/notes.txt": (
            "This is a simulated lunadash node.\n"
            "No real workload is running here; the mock shell only fakes commands.\n"
        ),
        "/root/.bashrc": "export PS1='root@mock:~# '\n",
        "/root/.profile": "# mock profile\n",
        "/root/.ssh/authorized_keys": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKey lunadash@mock\n",
        "/var/log/lunadash.log": f"{server_name}: mock connector active\n",
        "/var/log/syslog": "lunadash-mock: systemd[1]: Started daily cleanup.\n",
    }
    return files.get(posixpath.normpath(path))


MOCK_HELP = [
    "lunadash mock shell — available commands:",
    "  help            show this help",
    "  ls [-la]        list directory contents",
    "  pwd             print working directory",
    "  cd <dir>        change directory",
    "  uname -a        show system information",
    "  whoami          show current user",
    "  hostname        show host name",
    "  df -h           show disk usage",
    "  free -h         show memory usage",
    "  ps              list processes",
    "  top             static process snapshot",
    "  echo <text>     print text",
    "  cat <file>      print file contents",
    "  clear           clear the screen",
    "  exit            close the session",
]


# --------------------------------------------------------------------------- #
# Authorization helpers (sync; run in a worker thread from the async handler)
# --------------------------------------------------------------------------- #


def _authorize(server_id: int, token: str | None) -> tuple[int, Server | None]:
    """Return ``(0, server)`` when allowed, else ``(close_code, None)``."""
    if not token:
        return WS_UNAUTHORIZED, None
    try:
        claims = decode_token(token)
        user_id = int(claims["sub"])
    except (TokenError, KeyError, TypeError, ValueError):
        return WS_UNAUTHORIZED, None

    # The session is closed before the long-lived websocket loop starts; all
    # column values needed later are already loaded on the detached instance.
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is None or not user.enabled:
            return WS_UNAUTHORIZED, None
        server = db.get(Server, server_id)
        if server is None:
            return WS_NOT_FOUND, None
        if not can_access_server(user, server):
            return WS_FORBIDDEN, None
        return 0, server


# --------------------------------------------------------------------------- #
# Websocket plumbing
# --------------------------------------------------------------------------- #


async def _close_quietly(ws: WebSocket, code: int, reason: str | None = None) -> None:
    with contextlib.suppress(Exception):
        await ws.close(code=code, reason=reason)


async def _send_json(ws: WebSocket, payload: dict) -> None:
    with contextlib.suppress(Exception):
        await ws.send_text(json.dumps(payload, ensure_ascii=False))


async def _send_error(ws: WebSocket, message: str) -> None:
    await _send_json(ws, {"type": "error", "message": message})


# --------------------------------------------------------------------------- #
# Real SSH bridge
# --------------------------------------------------------------------------- #

DEFAULT_COLS = 80
DEFAULT_ROWS = 24


async def _stdout_to_ws(ws: WebSocket, proc: asyncssh.SSHClientProcess) -> None:
    while True:
        data = await proc.stdout.read(4096)
        if not data:
            return
        await ws.send_text(data.decode("utf-8", errors="replace"))


async def _ws_to_stdin(ws: WebSocket, proc: asyncssh.SSHClientProcess) -> None:
    while True:
        raw = await ws.receive_text()
        try:
            message = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            message = {"type": "data", "data": raw}
        if not isinstance(message, dict):
            continue

        kind = message.get("type")
        if kind == "data":
            data = message.get("data") or ""
            if not isinstance(data, str):
                data = str(data)
            if not data:
                continue
            try:
                proc.stdin.write(data.encode("utf-8"))
                await proc.stdin.drain()
            except (asyncssh.Error, OSError):
                return
        elif kind in ("resize", "init"):
            try:
                cols = int(message.get("cols") or 0)
                rows = int(message.get("rows") or 0)
            except (TypeError, ValueError):
                continue
            if cols > 0 and rows > 0:
                with contextlib.suppress(asyncssh.Error, OSError):
                    proc.change_terminal_size(cols, rows)


async def _run_ssh_shell(ws: WebSocket, conn: asyncssh.SSHClientConnection) -> None:
    try:
        proc = await conn.create_process(
            term_type="xterm-256color",
            term_size=(DEFAULT_COLS, DEFAULT_ROWS),
            encoding=None,
        )
    except (asyncssh.Error, OSError) as exc:
        await _send_error(ws, f"SSH 会话创建失败: {exc}")
        await _close_quietly(ws, WS_INTERNAL_ERROR)
        return

    await ws.send_text(json.dumps({"type": "ready", "mode": "ssh"}))

    stdout_task = asyncio.create_task(_stdout_to_ws(ws, proc), name="ssh-stdout")
    stdin_task = asyncio.create_task(_ws_to_stdin(ws, proc), name="ssh-stdin")
    try:
        done, pending = await asyncio.wait(
            {stdout_task, stdin_task}, return_when=asyncio.FIRST_COMPLETED
        )
        if stdout_task in done:
            # Remote shell exited (or dropped): tell the client, then close.
            code = proc.exit_status if proc.exit_status is not None else 0
            await _send_json(ws, {"type": "exit", "code": code})
            await _close_quietly(ws, 1000)
        for task in pending:
            task.cancel()
        await asyncio.gather(stdout_task, stdin_task, return_exceptions=True)
    finally:
        with contextlib.suppress(Exception):
            proc.kill()


async def _run_ssh_terminal(ws: WebSocket, server: Server) -> None:
    if server.connector != "ssh":
        await _send_error(ws, f"该服务器连接器暂不支持终端: {server.connector}")
        await _close_quietly(ws, WS_INTERNAL_ERROR)
        return
    if not vault.unlocked():
        await _close_quietly(ws, WS_VAULT_LOCKED, "vault_locked")
        return

    try:
        conn = await connect_server(server)
    except Exception as exc:  # asyncssh errors, missing config, TLS-like failures
        await _send_error(ws, f"SSH 连接失败: {exc}")
        await _close_quietly(ws, WS_INTERNAL_ERROR)
        return

    try:
        await _run_ssh_shell(ws, conn)
    finally:
        with contextlib.suppress(Exception):
            conn.close()
        with contextlib.suppress(Exception):
            await conn.wait_closed()


# --------------------------------------------------------------------------- #
# Mock shell (demo connector, also used by the e2e test)
# --------------------------------------------------------------------------- #


class MockShell:
    """Line-oriented fake bash with echo/backspace/Ctrl+C handling."""

    def __init__(self, ws: WebSocket, server_name: str) -> None:
        self.ws = ws
        self.server_name = server_name
        self.cwd = MOCK_HOME
        self.closed = False
        self._line = ""
        self._skip_lf = False
        self._esc = False

    # -- session loop ------------------------------------------------------ #

    async def run(self) -> None:
        await self._send(json.dumps({"type": "ready", "mode": "mock"}))
        await self._send(MOCK_WELCOME)
        await self._prompt()
        while not self.closed:
            raw = await self.ws.receive_text()
            kind, data = self._decode_input(raw)
            if kind == "data" and data:
                await self._feed(data)

    @staticmethod
    def _decode_input(raw: str) -> tuple[str, str]:
        """Accept both JSON control frames and bare keystroke frames."""
        try:
            message = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return "data", raw
        if not isinstance(message, dict):
            return "data", raw
        kind = message.get("type")
        if kind == "data":
            data = message.get("data") or ""
            return "data", data if isinstance(data, str) else str(data)
        if kind in ("resize", "init"):
            return "resize", ""
        return "ignore", ""

    async def _send(self, text: str) -> None:
        await self.ws.send_text(text)

    async def _write_lines(self, lines: Iterable[str]) -> None:
        text = "".join(f"{line}\r\n" for line in lines)
        if text:
            await self._send(text)

    def _prompt_text(self) -> str:
        if self.cwd == MOCK_HOME:
            display = "~"
        elif self.cwd.startswith(MOCK_HOME + "/"):
            display = "~" + self.cwd[len(MOCK_HOME) :]
        else:
            display = self.cwd or "/"
        return f"{MOCK_PROMPT_USER}@{self.server_name}:{display}# "

    async def _prompt(self) -> None:
        await self._send(self._prompt_text())

    # -- keystroke handling ------------------------------------------------ #

    async def _feed(self, data: str) -> None:
        for char in data:
            if self.closed:
                return
            if char in ("\r", "\n"):
                if char == "\n" and self._skip_lf:
                    self._skip_lf = False
                    continue
                self._skip_lf = char == "\r"
                await self._submit()
                continue
            self._skip_lf = False

            if char == "\x1b":  # swallow xterm CSI/SS3 sequences (arrows, F-keys)
                self._esc = True
                continue
            if self._esc:
                if char in "[O0123456789;":
                    continue
                self._esc = False
                continue

            if char in ("\x7f", "\x08"):  # backspace
                if self._line:
                    self._line = self._line[:-1]
                    await self._send("\b \b")
            elif char == "\x03":  # Ctrl+C
                self._line = ""
                await self._send("^C\r\n")
                await self._prompt()
            elif char == "\x04":  # Ctrl+D on an empty line behaves like EOF
                if not self._line:
                    await self._exit()
            elif char < " ":  # other control characters are ignored
                continue
            elif len(self._line) < 4096:
                self._line += char
                await self._send(char)

    async def _submit(self) -> None:
        await self._send("\r\n")
        line = self._line.strip()
        self._line = ""
        if line:
            await asyncio.sleep(MOCK_COMMAND_DELAY)
            await self._execute(line)
        if not self.closed:
            await self._prompt()

    async def _exit(self) -> None:
        if self.closed:
            return
        self.closed = True
        await self._send(json.dumps({"type": "exit", "code": 0}))
        await _close_quietly(self.ws, 1000)

    # -- command dispatch -------------------------------------------------- #

    async def _execute(self, line: str) -> None:
        parts = line.split()
        command = parts[0]

        if command == "help":
            await self._write_lines(MOCK_HELP)
        elif command == "pwd":
            await self._write_lines([self.cwd])
        elif command == "cd":
            await self._cd(parts[1] if len(parts) > 1 else "~")
        elif command == "ls":
            await self._ls(parts[1:])
        elif command == "uname":
            await self._write_lines(
                [
                    f"Linux {self.server_name} 5.15.0-lunadash #1 SMP PREEMPT_DYNAMIC "
                    f"Thu Nov 13 01:00:00 UTC 2026 x86_64 GNU/Linux"
                ]
            )
        elif command == "whoami":
            await self._write_lines([MOCK_PROMPT_USER])
        elif command == "hostname":
            await self._write_lines([self.server_name])
        elif command == "df":
            await self._write_lines(
                [
                    "Filesystem      Size  Used Avail Use% Mounted on",
                    "/dev/sda1        40G   12G   26G  32% /",
                    "tmpfs           2.0G     0  2.0G   0% /dev/shm",
                ]
            )
        elif command == "free":
            await self._write_lines(
                [
                    "               total        used        free      shared  buff/cache   available",
                    "Mem:           7.7Gi       2.1Gi       3.2Gi        96Mi       2.4Gi       5.2Gi",
                    "Swap:          2.0Gi          0B       2.0Gi",
                ]
            )
        elif command == "ps":
            await self._write_lines(
                [
                    "  PID TTY          TIME CMD",
                    "    1 ?        00:00:02 systemd",
                    "  812 ?        00:00:01 sshd",
                    " 2043 pts/0    00:00:00 bash",
                    " 2088 pts/0    00:00:00 ps",
                ]
            )
        elif command == "top":
            await self._write_lines(
                [
                    "top - 01:42:00 up 12 days,  3:14,  1 user,  load average: 0.08, 0.12, 0.09",
                    "Tasks: 112 total,   1 running, 111 sleeping,   0 stopped,   0 zombie",
                    "%Cpu(s):  1.3 us,  0.7 sy,  0.0 ni, 97.8 id,  0.2 wa,  0.0 hi,  0.0 si,  0.0 st",
                    "MiB Mem :   7872.0 total,   3291.4 free,   2153.0 used,   2427.6 buff/cache",
                    "MiB Swap:   2048.0 total,   2048.0 free,      0.0 used.   5301.2 avail Mem",
                    "",
                    "    PID USER      PR  NI    VIRT    RES    SHR S  %CPU  %MEM     TIME+ COMMAND",
                    "      1 root      20   0  167636  11240   8328 S   0.0   0.1   0:02.14 systemd",
                    "    812 root      20   0   15352   7420   6320 S   0.0   0.1   0:01.02 sshd",
                    "   2043 root      20   0   10680   5160   3420 S   0.0   0.1   0:00.05 bash",
                ]
            )
        elif command == "echo":
            await self._write_lines([line[len("echo") :].strip()])
        elif command == "cat":
            await self._cat(parts[1:])
        elif command == "clear":
            await self._send("\x1b[2J\x1b[H")
        elif command == "exit":
            await self._exit()
        else:
            await self._write_lines([f"bash: {command}: command not found"])

    # -- filesystem commands ---------------------------------------------- #

    def _resolve(self, target: str) -> str:
        if not target or target == "~":
            return MOCK_HOME
        if target.startswith("~/"):
            target = MOCK_HOME + target[1:]
        if not target.startswith("/"):
            target = posixpath.join(self.cwd, target)
        return posixpath.normpath(target)

    async def _cd(self, target: str) -> None:
        path = self._resolve(target)
        if path in MOCK_TREE:
            self.cwd = path
        else:
            await self._write_lines([f"bash: cd: {target}: No such file or directory"])

    async def _ls(self, args: list[str]) -> None:
        flags = "".join(arg for arg in args if arg.startswith("-"))
        targets = [arg for arg in args if not arg.startswith("-")]
        show_all = "a" in flags
        long_format = "l" in flags
        path = self._resolve(targets[0]) if targets else self.cwd

        if path in MOCK_TREE:
            names = MOCK_TREE[path]
            if not show_all:
                names = [name for name in names if not name.startswith(".")]
            names = sorted(names)
            if long_format:
                lines = ["total 12"]
                for name in names:
                    child = posixpath.join(path, name) if path != "/" else "/" + name
                    size = _MOCK_FILE_SIZES.get(child, 4096 if child in MOCK_TREE else 220)
                    mode = "drwxr-xr-x" if child in MOCK_TREE else "-rw-r--r--"
                    links = "2" if child in MOCK_TREE else "1"
                    lines.append(
                        f"{mode} {links} root root {size:>5} {MOCK_STAMP} {name}"
                    )
                await self._write_lines(lines)
            else:
                await self._write_lines(["  ".join(names)] if names else [])
        elif _mock_file(path, self.server_name) is not None:
            await self._write_lines([posixpath.basename(path)])
        else:
            await self._write_lines(
                [f"ls: cannot access '{targets[0] if targets else path}': "
                 f"No such file or directory"]
            )

    async def _cat(self, targets: list[str]) -> None:
        if not targets:
            await self._write_lines(["cat: missing operand"])
            return
        for target in targets:
            path = self._resolve(target)
            content = _mock_file(path, self.server_name)
            if content is not None:
                lines = content.split("\n")
                if lines and lines[-1] == "":
                    lines.pop()
                await self._write_lines(lines)
            elif path in MOCK_TREE:
                await self._write_lines([f"cat: {target}: Is a directory"])
            else:
                await self._write_lines([f"cat: {target}: No such file or directory"])


# --------------------------------------------------------------------------- #
# Route
# --------------------------------------------------------------------------- #


@router.websocket("/ws/servers/{server_id}/terminal")
async def terminal_websocket(websocket: WebSocket, server_id: int) -> None:
    await websocket.accept()

    status, server = await asyncio.to_thread(
        _authorize, server_id, websocket.cookies.get(COOKIE_NAME)
    )
    if status != 0 or server is None:
        await _close_quietly(websocket, status)
        return

    try:
        if server.connector == "mock" or server.kind == "mock":
            await MockShell(websocket, server.name).run()
        else:
            await _run_ssh_terminal(websocket, server)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("terminal session failed for server %s", server_id)
        await _close_quietly(websocket, WS_INTERNAL_ERROR)
