"""Interactive server-side (panel) installation flow."""

from __future__ import annotations

import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.envfile import dump_env

from . import core, service_assets
from .errors import InstallError, UserAbort
from .ui import UI

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8818
DEFAULT_LCHP_HOST = "0.0.0.0"
DEFAULT_LCHP_PORT = 17890
DEFAULT_RETRY = 10.0

MANAGED_ENV_KEYS = (
    "LUNADASH_HOST",
    "LUNADASH_PORT",
    "LUNADASH_HOME",
    "LUNADASH_JWT_SECRET",
    "LUNADASH_LCHP_HOST",
    "LUNADASH_LCHP_PORT",
    "LUNADASH_LCHP_RETRY",
    "LUNADASH_MASTER_PASSWORD",
)


@dataclass
class ServerConfig:
    repo: Path
    env_path: Path
    data_dir: Path
    host: str
    port: int
    lchp_host: str
    lchp_port: int
    lchp_retry: float
    jwt_secret: str
    master_password: str
    venv: Path
    install_deps: bool
    index_url: str
    skip_vendor: bool
    service_mode: str
    verify: bool
    service_registered: bool = False


def run(ui: UI, args: Any, repo: Path) -> int:
    core.ensure_python(ui)
    core.check_server_repo(repo)
    env_path = repo / ".env"

    ui.banner(
        "LunaDash 安装程序",
        f"服务端（面板） | 项目目录 {repo}",
    )

    existing = _read_existing(ui, env_path, args)
    if existing:
        ui.info("检测到已有 .env，进入更新模式（已有密钥与数据默认保留）")
    core.env_override_warnings(ui, MANAGED_ENV_KEYS)
    configured_env = os.environ.get("LUNADASH_ENV_FILE")
    if configured_env:
        configured_path = Path(configured_env).expanduser().resolve()
        if configured_path != env_path.resolve():
            ui.warn(
                f"当前环境变量 LUNADASH_ENV_FILE={configured_path} 指向其他文件；"
                f"面板启动时不会读取本次生成的 {env_path}。"
            )

    total = 5
    # ------------------------------------------------------------------ 1
    ui.section(1, total, "安装位置与数据目录")
    default_data = Path(
        args.data_dir or existing.get("LUNADASH_HOME") or (repo / "data")
    ).expanduser()
    data_dir = ui.ask_path(
        "数据目录（SQLite、凭据库、LunaConn 节点身份）",
        default_data,
        base=repo,
    )
    if data_dir.exists() and not data_dir.is_dir():
        raise InstallError(f"数据目录不是文件夹：{data_dir}")
    ui.kv("项目目录", repo)
    ui.kv("数据目录", data_dir)
    if not existing and (data_dir / "vault.json").exists():
        ui.warn("检测到该数据目录已有凭据库但没有 .env；将保留数据，仅生成运行配置。")

    # ------------------------------------------------------------------ 2
    ui.section(2, total, "网络与端口")
    host = ui.ask(
        "面板监听地址（127.0.0.1 仅本机；0.0.0.0 所有网卡）",
        args.host or existing.get("LUNADASH_HOST") or DEFAULT_HOST,
        validator=core.validate_host,
    )
    port = ui.ask_int(
        "面板端口",
        _int_setting(args.port or existing.get("LUNADASH_PORT"), DEFAULT_PORT),
    )
    lchp_host = ui.ask(
        "LCHP 混合端口监听地址",
        args.lchp_host or existing.get("LUNADASH_LCHP_HOST") or DEFAULT_LCHP_HOST,
        validator=core.validate_host,
    )
    lchp_port = ui.ask_int(
        "LCHP 端口（TCP+UDP，子机必须一致）",
        _int_setting(args.lchp_port or existing.get("LUNADASH_LCHP_PORT"), DEFAULT_LCHP_PORT),
    )

    def _validate_retry(value: str) -> str | None:
        try:
            number = float(value)
        except ValueError:
            return "请输入数字"
        if number < 1:
            return "重试间隔至少 1 秒"
        if number > 3600:
            return "重试间隔过大"
        return None

    lchp_retry = float(
        ui.ask(
            "LCHP 重试间隔（秒）",
            _float_setting(args.lchp_retry or existing.get("LUNADASH_LCHP_RETRY"), DEFAULT_RETRY),
            validator=_validate_retry,
        )
    )

    if not core.port_available(host, port):
        ui.warn(f"{host}:{port} 当前已被占用；如果面板正在运行可忽略。")
    if not core.port_available(lchp_host, lchp_port):
        ui.warn(f"LCHP TCP {lchp_host}:{lchp_port} 已被占用。")
    if not core.port_available(lchp_host, lchp_port, udp=True):
        ui.warn(f"LCHP UDP {lchp_host}:{lchp_port} 已被占用。")
    if host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
        ui.warn("面板将对其他主机可见；公网部署请置于 HTTPS 反向代理/VPN 之后。")

    # ------------------------------------------------------------------ 3
    ui.section(3, total, "安全设置")
    jwt_secret = _resolve_jwt(ui, existing, args)
    vault_path = data_dir / "vault.json"
    master_password = _resolve_master_password(ui, args, existing, vault_path)

    # ------------------------------------------------------------------ 4
    ui.section(4, total, "运行环境")
    venv = ui.ask_path(
        "Python 虚拟环境目录",
        Path(args.venv or existing.get("LUNADASH_VENV") or (repo / ".venv")).expanduser(),
        base=repo,
    )
    install_deps = not args.skip_deps
    if install_deps:
        install_deps = ui.confirm("创建/更新虚拟环境并安装依赖？", True)
    else:
        ui.info("已跳过依赖安装（--skip-deps）")

    index_url = ""
    if install_deps:
        index_url = ui.ask(
            "PyPI 镜像地址（留空使用默认源）",
            args.index_url or "",
            validator=_validate_index_url,
            allow_empty=True,
        )

    skip_vendor = bool(args.skip_vendor)
    if skip_vendor:
        ui.info("已跳过前端静态资源下载（--skip-vendor）")
    elif core.vendor_ready(repo):
        ui.ok("前端静态资源已就绪")
    else:
        skip_vendor = not ui.confirm("下载前端静态资源（Bootstrap/ECharts/Icons）？", True)

    # ------------------------------------------------------------------ 5
    ui.section(5, total, "确认并安装")
    service_mode = _choose_service_mode(ui, args)
    scope = _resolve_scope(service_mode, args)

    cfg = ServerConfig(
        repo=repo,
        env_path=env_path,
        data_dir=data_dir,
        host=host,
        port=port,
        lchp_host=lchp_host,
        lchp_port=lchp_port,
        lchp_retry=lchp_retry,
        jwt_secret=jwt_secret,
        master_password=master_password,
        venv=venv,
        install_deps=install_deps,
        index_url=index_url,
        skip_vendor=skip_vendor,
        service_mode=service_mode,
        verify=bool(args.verify) if args.verify is not None else ui.confirm(
            "安装完成后执行启动自检？", True
        ),
    )

    _print_summary(ui, cfg)
    if not ui.confirm("确认开始安装？", True):
        raise UserAbort("已取消，未做任何更改")

    if args.dry_run:
        _print_plan(ui, cfg)
        ui.ok("DRY-RUN 完成：未写入任何文件")
        return 0

    _install(ui, cfg, existing, scope)
    _final_report(ui, cfg, scope)
    return 0


# --------------------------------------------------------------------------- #
# configuration collection
# --------------------------------------------------------------------------- #


def _read_existing(ui: UI, env_path: Path, args: Any) -> dict[str, str]:
    if not env_path.exists():
        return {}
    try:
        return core.read_env_file(env_path)
    except InstallError as exc:
        if args.reset_env:
            ui.warn(f"{exc}（按 --reset-env 重建）")
            return {}
        ui.warn(str(exc))
        if ui.assume_yes:
            raise
        if ui.confirm("是否备份现有 .env 并重新生成？", True):
            return {}
        raise UserAbort("已取消，未做任何更改") from exc


def _resolve_jwt(ui: UI, existing: dict[str, str], args: Any) -> str:
    current = existing.get("LUNADASH_JWT_SECRET", "")
    secure_current = len(current) >= 32 and current != "dev-only-insecure-secret-change-me"
    if args.rotate_jwt:
        ui.info("将生成新的 JWT 密钥（现有登录会话会失效）")
        ui.kv("JWT 密钥", "将重新生成")
        return secrets.token_urlsafe(48)
    if secure_current:
        ui.kv("JWT 密钥", "保留现有值（已隐藏）")
        return current
    ui.info("将生成 48 字节随机 JWT 密钥")
    ui.kv("JWT 密钥", "将自动生成")
    return secrets.token_urlsafe(48)


def _resolve_master_password(
    ui: UI,
    args: Any,
    existing: dict[str, str],
    vault_path: Path,
) -> str:
    existing_password = existing.get("LUNADASH_MASTER_PASSWORD", "")
    if not vault_path.exists():
        ui.info("首次安装：请启动面板后在网页完成初始化（管理员账号 + 主密码）。")
        ui.info("安装程序不会预写主密码，避免与网页设置不一致导致凭据库无法解锁。")
        if args.master_password or existing_password or args.auto_unlock:
            ui.warn("本次未安装凭据库，因此忽略自动解锁主密码设置。")
        return ""

    default_enabled = bool(existing_password) if args.auto_unlock is None else bool(args.auto_unlock)
    enabled = ui.confirm(
        "配置自动解锁主密码（明文写入 .env，便于无人值守启动）？",
        default_enabled,
    )
    if not enabled:
        return ""

    candidate = args.master_password or os.environ.get("LUNADASH_INSTALL_MASTER_PASSWORD") or existing_password
    if candidate and ui.assume_yes:
        return candidate
    if candidate:
        ui.info("回车可保留现有主密码；输入新值时请确保与凭据库主密码一致。")
        return ui.ask_secret(
            "凭据库主密码",
            default=candidate,
            keep_existing=True,
            min_len=1,
        )
    return ui.ask_secret("凭据库主密码", confirm=True, min_len=1)

def _int_setting(value: object, fallback: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback


def _float_setting(value: object, fallback: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback


def _validate_index_url(value: str) -> str | None:
    if not value:
        return None
    if not re.match(r"^(https?://|file:)", value):
        return "镜像地址需以 http://、https:// 或 file: 开头"
    return None


def _choose_service_mode(ui: UI, args: Any) -> str:
    """Return one of: none, user, system, task."""
    if os.name == "nt":
        if args.service is True:
            return "task"
        if args.service is False or ui.assume_yes:
            return "none"
        return ui.choose(
            "是否注册登录自启计划任务？",
            [
                ("none", "仅生成脚本", "稍后可手动运行 deploy\\install-task.ps1"),
                ("task", "注册计划任务", "登录 Windows 后自动启动，无需管理员"),
            ],
            "none",
        )

    if platform.system() != "Linux":
        if args.service:
            ui.warn("当前平台未提供自动注册服务；将只生成启动脚本。")
        return "none"

    if args.service is True:
        return args.service_scope or ("system" if core.is_admin() else "user")
    if args.service is False or ui.assume_yes:
        return "none"

    options = [
        ("none", "仅生成启动脚本与 systemd 单元", "稍后手动安装"),
        ("user", "安装为当前用户服务", "无需 root，登录后运行"),
    ]
    default = "none"
    options.append(("system", "安装为系统服务", "开机即启动；没有 root 时只生成文件"))
    if args.service_scope:
        default = args.service_scope
    return ui.choose("是否安装并启用 systemd 服务？", options, default)


def _resolve_scope(service_mode: str, args: Any) -> str:
    if service_mode in ("user", "system"):
        return service_mode
    if args.service_scope:
        return args.service_scope
    return "system" if core.is_admin() else "user"


# --------------------------------------------------------------------------- #
# execution
# --------------------------------------------------------------------------- #


def _render_env(cfg: ServerConfig, existing: dict[str, str]) -> str:
    managed = {
        "LUNADASH_HOST": cfg.host,
        "LUNADASH_PORT": str(cfg.port),
        "LUNADASH_HOME": str(cfg.data_dir),
        "LUNADASH_JWT_SECRET": cfg.jwt_secret,
        "LUNADASH_LCHP_HOST": cfg.lchp_host,
        "LUNADASH_LCHP_PORT": str(cfg.lchp_port),
        "LUNADASH_LCHP_RETRY": f"{cfg.lchp_retry:g}",
    }
    if cfg.master_password:
        managed["LUNADASH_MASTER_PASSWORD"] = cfg.master_password
    extras = {key: value for key, value in existing.items() if key not in MANAGED_ENV_KEYS}
    header = (
        "LunaDash 服务端配置（由 install.py 生成）\n"
        f"生成时间：{core.now_stamp()}\n"
        "重新运行安装程序会重写本文件；真实环境变量优先级更高。\n"
        "本文件包含 JWT 密钥/主密码，请勿提交到版本库。"
    )
    text = dump_env(managed, header=header)
    if extras:
        text += "\n# 以下变量由用户自定义，安装程序会保留\n"
        text += dump_env(extras)
    return text


def _print_summary(ui: UI, cfg: ServerConfig) -> None:
    auto_unlock = "是" if cfg.master_password else "否"
    service = {
        "none": "仅生成服务文件",
        "user": "systemd 用户服务",
        "system": "systemd 系统服务",
        "task": "Windows 登录自启计划任务",
    }.get(cfg.service_mode, cfg.service_mode)
    ui.summary(
        "安装摘要",
        [
            ("项目目录", cfg.repo),
            ("数据目录", cfg.data_dir),
            ("面板监听", core.format_host_port(cfg.host, cfg.port)),
            ("LCHP 监听", core.format_host_port(cfg.lchp_host, cfg.lchp_port) + " (TCP+UDP)"),
            ("自动解锁", auto_unlock),
            ("虚拟环境", cfg.venv),
            ("安装依赖", core.fmt_bool(cfg.install_deps)),
            ("前端资源", "跳过" if cfg.skip_vendor else "检查/下载"),
            ("自启动", service),
            ("启动自检", core.fmt_bool(cfg.verify)),
        ],
    )


def _print_plan(ui: UI, cfg: ServerConfig) -> None:
    python = core.venv_python(cfg.venv)
    lines = [
        f"写入 {cfg.env_path}（权限 600，秘密值不打印）",
        f"创建数据目录 {cfg.data_dir}",
    ]
    if cfg.install_deps:
        requirements = "requirements.txt"
        lines.append(f"创建/复用虚拟环境 {cfg.venv}，安装 {requirements}")
    if not cfg.skip_vendor:
        lines.append("检查并下载 static/vendor 前端资源")
    lines.append(f"生成部署文件到 {cfg.repo / 'deploy'}")
    if cfg.service_mode != "none":
        lines.append(f"注册/启用自启动：{cfg.service_mode}")
    if cfg.verify:
        lines.append("使用临时数据目录启动面板并请求 /api/health")
    lines.append(f"最终启动命令：{python} -m app.main（监听地址来自 .env）")
    for line in lines:
        ui.detail(f"- {line}")


def _install(ui: UI, cfg: ServerConfig, existing: dict[str, str], scope: str) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    env_text = _render_env(cfg, existing)

    deploy = cfg.repo / "deploy"
    backup_dir = deploy / "backups"
    if cfg.env_path.exists():
        try:
            old_text = cfg.env_path.read_text(encoding="utf-8-sig")
        except OSError:
            old_text = None
        if old_text != env_text:
            saved = core.backup_file(cfg.env_path, backup_dir)
            if saved:
                ui.info(f"已备份原配置：{saved}")

    core.write_text(cfg.env_path, env_text, mode=0o600)
    ui.ok(f"已写入配置：{cfg.env_path}")

    if cfg.install_deps:
        try:
            python = core.ensure_venv(
                ui,
                cfg.repo,
                cfg.venv,
                install_deps=True,
                agent=False,
                index_url=cfg.index_url,
            )
        except InstallError:
            ui.error("依赖安装失败；.env 已写入，修复网络或 Python 后可重新运行安装程序。")
            raise
    else:
        python = core.venv_python(cfg.venv)
        if not python.exists():
            ui.warn(f"虚拟环境不存在：{python}（服务/自检将无法启动）")

    if not cfg.skip_vendor:
        if python.exists():
            core.download_vendor(ui, cfg.repo, python)
        else:
            ui.warn("跳过前端资源下载：虚拟环境 Python 不存在。")

    assets = service_assets.write_server_assets(
        cfg.repo,
        cfg.data_dir,
        python,
        scope=scope,
        user=core.current_user(),
    )
    ui.ok(f"已生成启动/服务文件：{assets.deploy_dir}")

    registered = False
    if cfg.service_mode != "none":
        registered = service_assets.register_service(ui, assets, scope)
    cfg.service_registered = registered
    if not registered and cfg.service_mode != "none":
        ui.warn("自启动服务未启用；可使用生成的脚本手动安装。")

    if cfg.verify:
        _verify(ui, cfg, python)


def _terminate(process: subprocess.Popen[str]) -> str:
    if process.poll() is None:
        process.terminate()
    try:
        output, _ = process.communicate(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
    return output or ""


def _verify(ui: UI, cfg: ServerConfig, python: Path) -> bool:
    if not python.exists():
        ui.warn("跳过启动自检：虚拟环境 Python 不存在。")
        return False
    try:
        workspace = core.make_work_dir(cfg.repo, ".tmp-install-check-")
    except (OSError, InstallError) as exc:
        ui.warn(f"无法创建自检临时目录：{exc}")
        return False
    port = core.free_port("127.0.0.1")
    env = os.environ.copy()
    env.update(
        {
            "LUNADASH_ENV_FILE": str(workspace / "missing.env"),
            "LUNADASH_HOME": str(workspace / "home"),
            "LUNADASH_HOST": "127.0.0.1",
            "LUNADASH_PORT": str(port),
            "LUNADASH_LCHP_ENABLED": "0",
            "LUNADASH_MASTER_PASSWORD": "",
            "LUNADASH_JWT_SECRET": "installer-verification-secret",
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    command = [
        str(python),
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    ui.info("启动自检：临时启动面板并请求 /api/health ...")
    try:
        process = subprocess.Popen(
            command,
            cwd=str(cfg.repo),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        ui.warn(f"无法启动自检进程：{exc}")
        shutil.rmtree(workspace, ignore_errors=True)
        return False

    deadline = time.time() + 30
    healthy = False
    last_error = ""
    try:
        while time.time() < deadline:
            if process.poll() is not None:
                break
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(
                    f"http://127.0.0.1:{port}/api/health", timeout=1.5
                ) as response:
                    payload = json.loads(response.read().decode("utf-8", "replace"))
                if payload.get("ok"):
                    healthy = True
                    break
            except Exception as exc:  # noqa: BLE001 - retry until deadline
                last_error = str(exc)
            time.sleep(0.5)
    finally:
        output = _terminate(process)
        shutil.rmtree(workspace, ignore_errors=True)

    if healthy:
        ui.ok("自检通过：/api/health 正常")
        return True
    ui.warn(f"自检失败：{last_error or '进程提前退出'}")
    tail = core.tail_text(output, 25)
    if tail:
        ui.detail(tail)
    return False


def _final_report(ui: UI, cfg: ServerConfig, scope: str) -> None:
    display_host = cfg.host
    if display_host in ("0.0.0.0", "::", "[::]"):
        display_host = "127.0.0.1"
    base_url = "http://" + core.format_host_port(display_host, cfg.port)
    start_script = (
        cfg.repo / "deploy" / "start-panel.bat"
        if os.name == "nt"
        else cfg.repo / "deploy" / "start-panel.sh"
    )
    ui.blank()
    ui.ok("服务端安装完成")
    ui.summary(
        "访问信息",
        [
            ("面板地址", base_url),
            ("配置文件", cfg.env_path),
            ("数据目录", cfg.data_dir),
            ("虚拟环境", cfg.venv),
            ("启动脚本", start_script),
            ("部署目录", cfg.repo / "deploy"),
        ],
    )
    ui.blank()
    ui.info("下一步：")
    if cfg.service_mode != "none" and cfg.service_registered:
        if cfg.service_mode == "task":
            ui.detail("1. 计划任务已注册；重新登录 Windows 后自动启动。")
        else:
            ui.detail(f"1. 服务已按 {scope} 范围配置；用 systemctl status 查看运行状态。")
    elif cfg.service_mode != "none":
        ui.detail("1. 自启动未启用；请按上文提示手动安装 deploy/ 下的服务脚本。")
    else:
        ui.detail(f"1. 启动面板：{start_script}")
        if os.name != "nt":
            ui.detail(f"   或：bash {start_script}")
    ui.detail(f"2. 浏览器打开 {base_url}，完成管理员账号与主密码初始化。")
    ui.detail("3. 在 LunaConn 页添加子机节点；子机侧运行 python install.py client。")
    ui.detail("4. 防火墙仅按需放行面板端口与 LCHP 端口（默认 17890 TCP+UDP）。")
    if cfg.host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
        ui.blank()
        ui.warn("面板监听非回环地址：请确认已使用防火墙/VPN，生产环境建议加 HTTPS 反向代理。")
    if cfg.master_password:
        ui.blank()
        ui.warn("已启用主密码自动解锁：请确保 .env 权限受控，且密码与凭据库一致。")
