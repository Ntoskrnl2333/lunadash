"""Shared helpers for the interactive installer (standard library only)."""

from __future__ import annotations

import contextlib
import getpass
import importlib.util
import os
import platform
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence


from .errors import InstallError
from .ui import UI

MIN_PYTHON = (3, 11)
SERVER_REQUIREMENTS = "requirements.txt"
AGENT_REQUIREMENTS = "requirements-agent.txt"

_HOST_RE = re.compile(r"^[A-Za-z0-9_.:\-\[\]]+$")
_ENDPOINT_SPLIT_RE = re.compile(r"[,，;；\s]+")


# --------------------------------------------------------------------------- #
# repository / python
# --------------------------------------------------------------------------- #


def resolve_repo(explicit: str | os.PathLike[str] | None = None) -> Path:
    if explicit:
        repo = Path(explicit).expanduser()
    else:
        repo = Path(__file__).resolve().parent.parent
    repo = repo.resolve()
    if not (repo / "app").is_dir() or not (repo / "agents").is_dir():
        raise InstallError(f"{repo} 不是 LunaDash 项目目录（缺少 app/ 或 agents/）")
    return repo


def check_server_repo(repo: Path) -> None:
    missing = [
        rel
        for rel in ("app/main.py", "app/config.py", "requirements.txt", "static")
        if not (repo / rel).exists()
    ]
    if missing:
        raise InstallError(f"服务端文件不完整，缺少：{', '.join(missing)}")


def check_client_repo(repo: Path) -> None:
    missing = [
        rel
        for rel in ("agents/lunaconn_agent.py", "app/lchp/__init__.py")
        if not (repo / rel).exists()
    ]
    if missing:
        raise InstallError(f"子机文件不完整，缺少：{', '.join(missing)}")
    if not (repo / "requirements.txt").exists():
        raise InstallError("缺少 requirements.txt，无法安装子机运行依赖")


def ensure_python(ui: UI) -> None:
    if sys.version_info < MIN_PYTHON:
        raise InstallError(
            f"需要 Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 或更高版本，"
            f"当前为 {platform.python_version()}（{sys.executable}）"
        )
    ui.debug(f"Python {platform.python_version()} ({sys.executable})")


def venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def ensure_venv(
    ui: UI,
    repo: Path,
    venv_dir: Path,
    *,
    install_deps: bool,
    agent: bool = False,
    index_url: str = "",
) -> Path:
    python = venv_python(venv_dir)
    if not python.exists():
        if not install_deps:
            raise InstallError(
                f"虚拟环境不存在：{python}。请去掉 --skip-deps 让安装程序创建，"
                "或先手动创建 .venv 并安装依赖。"
            )
        ui.info(f"创建虚拟环境：{venv_dir}")
        run(ui, [sys.executable, "-m", "venv", str(venv_dir)], cwd=repo, timeout=300)
        if not python.exists():
            raise InstallError(f"虚拟环境创建失败：{python} 不存在")
    if not install_deps:
        ui.info("已跳过依赖安装（--skip-deps）")
        return python

    requirements = repo / (AGENT_REQUIREMENTS if agent else SERVER_REQUIREMENTS)
    if agent and not requirements.exists():
        requirements = repo / SERVER_REQUIREMENTS
    if not requirements.exists():
        raise InstallError(f"找不到依赖文件：{requirements}")

    command = [
        str(python),
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--no-input",
        "--progress-bar",
        "off",
        "-r",
        str(requirements),
    ]
    if index_url:
        command.extend(["--index-url", index_url])
        if index_url.startswith("http://"):
            host = re.sub(r"^http://", "", index_url).split("/", 1)[0].split(":", 1)[0]
            if host:
                command.extend(["--trusted-host", host])
    ui.info(f"安装依赖：{requirements.name}（首次可能需要 1-3 分钟）")
    run(ui, command, cwd=repo, timeout=1800)
    ui.ok("Python 依赖安装完成")
    return python


# --------------------------------------------------------------------------- #
# subprocess
# --------------------------------------------------------------------------- #


def display_command(command: Sequence[object]) -> str:
    args = [str(item) for item in command]
    if os.name == "nt":
        return subprocess.list2cmdline(args)
    return shlex.join(args)


def run(
    ui: UI,
    command: Sequence[object],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    check: bool = True,
) -> tuple[int, list[str]]:
    shown = display_command(command)
    ui.debug(f"$ {shown}")
    try:
        process = subprocess.Popen(
            [str(item) for item in command],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise InstallError(f"无法执行命令 {shown}: {exc}") from exc
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        output, _ = process.communicate()
        raise InstallError(f"命令超时（{timeout} 秒）：{shown}\n{tail_text(output)}") from exc
    lines = (output or "").splitlines()
    if ui.verbose:
        for line in lines:
            ui.detail(line)
    if check and process.returncode != 0:
        raise InstallError(
            f"命令失败（退出码 {process.returncode}）：{shown}\n{tail_text(output)}"
        )
    return process.returncode, lines


def tail_text(text: str | None, lines: int = 20) -> str:
    if not text:
        return ""
    parts = text.splitlines()
    return "\n".join(parts[-lines:])


# --------------------------------------------------------------------------- #
# files
# --------------------------------------------------------------------------- #


def _restrict_acl(path: Path) -> None:
    """Give only SYSTEM, Administrators and the current user access (Windows).

    os.chmod cannot express an ACL on Windows, so a file written with mode
    0o600 would otherwise inherit whatever the install directory allows
    (a shared C:\\lunadash or a zip-extracted tree can be readable by Users).
    """
    user = os.environ.get("USERNAME") or ""
    if not user:
        return
    try:
        subprocess.run(
            [
                "icacls",
                str(path),
                "/inheritance:r",
                "/grant:r",
                "*S-1-5-18:(F)",
                "*S-1-5-32-544:(F)",
                f"{user}:(F)",
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def write_text(
    path: Path,
    text: str,
    *,
    mode: int | None = None,
    crlf: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n")
    if crlf:
        normalized = normalized.replace("\n", "\r\n")
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_bytes(normalized.encode("utf-8"))
        os.replace(temporary, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise InstallError(f"无法写入 {path}: {exc}") from exc
    if mode is not None:
        if os.name == "nt":
            _restrict_acl(path)
        else:
            with contextlib.suppress(OSError):
                os.chmod(path, mode)



def make_work_dir(parent: Path, prefix: str = ".tmp-") -> Path:
    """Create an accessible temporary directory inside ``parent``.

    ``tempfile.mkdtemp`` can produce directories whose Windows ACLs are not
    usable inside restricted sandboxes, so use a plain ``mkdir`` with a random
    suffix instead.
    """
    parent.mkdir(parents=True, exist_ok=True)
    for _ in range(32):
        candidate = parent / f"{prefix}{secrets.token_hex(4)}"
        try:
            candidate.mkdir()
            return candidate
        except FileExistsError:
            continue
    raise InstallError(f"无法在 {parent} 下创建临时目录")


def backup_file(path: Path, backup_dir: Path) -> Path | None:
    if not path.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = backup_dir / f"{path.name}.{stamp}"
    counter = 1
    while candidate.exists():
        candidate = backup_dir / f"{path.name}.{stamp}-{counter}"
        counter += 1
    try:
        shutil.copy2(path, candidate)
    except OSError as exc:
        raise InstallError(f"无法备份 {path}: {exc}") from exc
    if os.name == "nt":
        _restrict_acl(candidate)
    else:
        with contextlib.suppress(OSError):
            os.chmod(candidate, 0o600)
    return candidate



def read_env_file(path: Path) -> dict[str, str]:
    from app.envfile import parse_env

    if not path.is_file():
        return {}
    try:
        return parse_env(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise InstallError(f"无法读取 {path}: {exc}") from exc


# --------------------------------------------------------------------------- #
# vendor assets
# --------------------------------------------------------------------------- #


def vendor_files(repo: Path) -> list[str]:
    script = repo / "scripts" / "download_vendor.py"
    if not script.is_file():
        return []
    try:
        spec = importlib.util.spec_from_file_location("_lunadash_download_vendor", script)
        if spec is None or spec.loader is None:
            return []
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        files = getattr(module, "FILES", {})
        return list(files) if isinstance(files, dict) else []
    except Exception:  # noqa: BLE001 - optional helper
        return []


def vendor_ready(repo: Path) -> bool:
    files = vendor_files(repo)
    if not files:
        return False
    base = repo / "static" / "vendor"
    return all((base / rel).is_file() and (base / rel).stat().st_size > 0 for rel in files)


def download_vendor(ui: UI, repo: Path, python: Path, *, force: bool = False) -> bool:
    script = repo / "scripts" / "download_vendor.py"
    if not force and vendor_ready(repo):
        ui.ok("前端静态资源已就绪")
        return True
    if not script.is_file():
        ui.warn(f"找不到前端资源下载脚本：{script}")
        return False
    ui.info("下载前端静态资源（Bootstrap / ECharts / Icons）...")
    rc, lines = run(ui, [str(python), str(script)], cwd=repo, timeout=300, check=False)
    for line in lines:
        ui.detail(line)
    if rc != 0 or not vendor_ready(repo):
        ui.warn("前端静态资源下载不完整；页面可能无法正常显示。")
        ui.detail(f"可在网络恢复后运行：{python} {script}")
        return False
    ui.ok("前端静态资源就绪")
    return True


# --------------------------------------------------------------------------- #
# sockets / platform
# --------------------------------------------------------------------------- #


def port_available(host: str, port: int, *, udp: bool = False) -> bool:
    bind_host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    sock_type = socket.SOCK_DGRAM if udp else socket.SOCK_STREAM
    try:
        sock = socket.socket(family, sock_type)
    except OSError:
        return False
    try:
        sock.bind((bind_host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def free_port(host: str = "127.0.0.1") -> int:
    bind_host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((bind_host, 0))
        return int(sock.getsockname()[1])


def is_admin() -> bool:
    if os.name == "nt":
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return False
    try:
        return os.geteuid() == 0  # type: ignore[attr-defined]
    except AttributeError:
        return False


def current_user() -> str:
    return (
        os.environ.get("USER")
        or os.environ.get("USERNAME")
        or getpass.getuser()
    )


def systemd_available() -> bool:
    return platform.system() == "Linux" and Path("/run/systemd/system").is_dir()


def nssm_available() -> bool:
    return shutil.which("nssm") is not None


def powershell_available() -> bool:
    return shutil.which("powershell") is not None or shutil.which("pwsh") is not None


def now_stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def env_override_warnings(ui: UI, keys: Iterable[str]) -> None:
    active = [key for key in keys if key in os.environ]
    for key in active:
        ui.warn(f"环境变量 {key} 已设置，启动时会覆盖 .env 中的同名值")


# --------------------------------------------------------------------------- #
# validation / parsing
# --------------------------------------------------------------------------- #


def validate_host(value: str) -> str | None:
    if not value:
        return "地址不能为空"
    if len(value) > 253:
        return "地址过长"
    if any(char.isspace() for char in value):
        return "地址不能包含空格"
    if "[" in value or "]" in value:
        return "请使用不带方括号的地址（IPv6 示例：::1）"
    if not _HOST_RE.fullmatch(value):
        return "地址只能包含字母、数字、点、冒号、连字符"
    return None


def validate_port(value: str) -> str | None:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return "端口必须是整数"
    if not 1 <= port <= 65535:
        return "端口范围是 1-65535"
    return None


def normalize_endpoint(value: str, default_port: int = 17890) -> str:
    raw = value.strip()
    if not raw:
        raise ValueError("端点不能为空")
    if raw.startswith("["):
        host, separator, rest = raw[1:].partition("]")
        if not separator:
            raise ValueError("IPv6 端点缺少右方括号 ]")
        if rest.startswith(":"):
            port_text = rest[1:]
        elif rest:
            raise ValueError("IPv6 端点格式应为 [地址]:端口")
        else:
            port_text = ""
        if not host:
            raise ValueError("端点缺少主机地址")
        problem = validate_host(host)
        if problem:
            raise ValueError(problem)
        try:
            port = int(port_text) if port_text else default_port
        except ValueError as exc:
            raise ValueError("端点端口必须是整数") from exc
        if not 1 <= port <= 65535:
            raise ValueError("端点端口范围是 1-65535")
        return f"[{host}]:{port}"
    if raw.count(":") > 1:
        raise ValueError("IPv6 地址请使用 [地址]:端口 格式")
    if raw.count(":") == 1:
        host, port_text = raw.rsplit(":", 1)
    else:
        host, port_text = raw, ""
    if not host:
        raise ValueError("端点缺少主机地址")
    problem = validate_host(host)
    if problem:
        raise ValueError(problem)
    if any(char.isspace() for char in host):
        raise ValueError("端点不能包含空格")
    try:
        port = int(port_text) if port_text else default_port
    except ValueError as exc:
        raise ValueError("端点端口必须是整数") from exc
    if not 1 <= port <= 65535:
        raise ValueError("端点端口范围是 1-65535")
    return f"{host}:{port}"


def split_endpoints(text: str, default_port: int = 17890) -> tuple[list[str], str | None]:
    endpoints: list[str] = []
    for token in _ENDPOINT_SPLIT_RE.split(text.strip()):
        if not token:
            continue
        try:
            endpoint = normalize_endpoint(token, default_port)
        except ValueError as exc:
            return [], str(exc)
        if endpoint not in endpoints:
            endpoints.append(endpoint)
    return endpoints, None


def parse_endpoint_list(values: Iterable[str], default_port: int = 17890) -> list[str]:
    endpoints: list[str] = []
    for value in values:
        for token in _ENDPOINT_SPLIT_RE.split(str(value).strip()):
            if not token:
                continue
            endpoint = normalize_endpoint(token, default_port)
            if endpoint not in endpoints:
                endpoints.append(endpoint)
    return endpoints


def parse_transports(value: str) -> list[str]:
    transports: list[str] = []
    for token in re.split(r"[,，\s]+", value.strip().lower()):
        if not token:
            continue
        if token not in ("udp", "tcp"):
            raise ValueError("传输方式只能是 udp 或 tcp")
        if token not in transports:
            transports.append(token)
    if not transports:
        raise ValueError("至少选择一种传输方式")
    return transports


def parse_services(value: str, allowed: Sequence[str]) -> list[str]:
    selected: list[str] = []
    for token in re.split(r"[,，\s]+", value.strip().lower()):
        if not token:
            continue
        if token not in allowed:
            raise ValueError(f"未知服务 {token}，可选：{', '.join(allowed)}")
        if token not in selected:
            selected.append(token)
    if not selected:
        raise ValueError("至少选择一个服务")
    return [name for name in allowed if name in set(selected)]


def format_host_port(host: str, port: int) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def fmt_bool(value: bool) -> str:
    return "是" if value else "否"


def human_list(values: Iterable[object]) -> str:
    items = [str(item) for item in values]
    return ", ".join(items) if items else "（无）"


