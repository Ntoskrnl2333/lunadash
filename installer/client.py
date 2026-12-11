"""Interactive client-side (LunaConn agent) installation flow."""

from __future__ import annotations

import json
import os
import platform
import secrets
import socket
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from . import core, service_assets
from .errors import InstallError, UserAbort
from .ui import UI

DEFAULT_PORT = 17890
DEFAULT_SSH_PORT = 22
DEFAULT_RDP_PORT = 3389
ALLOWED_SERVICES = ("control", "status", "ssh", "rdp", "file")

SERVICE_OPTIONS = [
    ("control", "control", "节点信息与测试"),
    ("status", "status", "每 5 秒上报 CPU/内存/磁盘/网络"),
    ("ssh", "ssh", "代理本机 SSH 端口"),
    ("rdp", "rdp", "代理本机 RDP 端口"),
    ("file", "file", "文件浏览/上传/下载（需根目录白名单）"),
]


@dataclass
class ClientConfig:
    repo: Path
    config_path: Path
    sidecar_path: Path
    node_id: str
    node_name: str
    listen: str
    port: int
    direction: str  # agent | panel | both
    dash_node_id: str
    endpoints: list[str]
    transports: list[str]
    psk: str
    psk_is_new: bool
    services: list[str]
    ssh_port: int
    rdp_port: int
    file_roots: list[str]
    file_write: bool
    venv: Path
    install_deps: bool
    index_url: str
    service_mode: str
    scope: str
    verify: bool
    service_registered: bool = False


def run(ui: UI, args: Any, repo: Path) -> int:
    core.ensure_python(ui)
    core.check_client_repo(repo)

    config_path = _resolve_config_path(args.config, repo)
    sidecar_path = _sidecar_path(config_path)
    sidecar = _load_sidecar(ui, sidecar_path)
    existing_config = config_path.exists()

    ui.banner(
        "LunaDash 安装程序",
        f"子机（LunaConn agent） | 项目目录 {repo}",
    )
    if existing_config:
        if sidecar:
            ui.info(f"检测到已有配置，进入更新模式：{config_path}")
        else:
            ui.warn(
                f"检测到已有配置，但没有安装状态文件 {sidecar_path.name}；"
                "无法自动恢复 node_id/PSK。"
            )
        if not args.force:
            if ui.assume_yes:
                raise InstallError(
                    f"配置已存在：{config_path}。非交互覆盖请加 --force（会自动备份）。"
                )
            if not ui.confirm("是否覆盖现有配置（自动备份到 deploy/backups）？", True):
                raise UserAbort("已取消，未做任何更改")

    total = 5
    # ------------------------------------------------------------------ 1
    ui.section(1, total, "子机节点身份")
    ui.info("node_id 必须与面板 LunaConn 页中的节点一致；更新安装时默认保留。")
    node_id = ui.ask(
        "节点 ID",
        args.node_id or _side_str(sidecar, "node_id") or str(uuid.uuid4()),
        validator=_validate_node_id,
    )
    node_name = ui.ask(
        "节点名称（面板中显示）",
        args.node_name or _side_str(sidecar, "node_name") or _default_node_name(),
        validator=_validate_node_name,
    )
    listen = ui.ask(
        "监听地址（0.0.0.0 允许面板拨入；127.0.0.1 仅本机）",
        args.listen or _side_str(sidecar, "listen") or "0.0.0.0",
        validator=core.validate_host,
    )
    port = ui.ask_int(
        "LCHP 监听端口（TCP+UDP）",
        args.agent_port or _side_int(sidecar, "port") or DEFAULT_PORT,
    )
    if not core.port_available(listen, port):
        ui.warn(f"{listen}:{port} TCP 已被占用；如果本机已有 agent 运行可忽略。")
    if not core.port_available(listen, port, udp=True):
        ui.warn(f"{listen}:{port} UDP 已被占用；如果本机已有 agent 运行可忽略。")

    # ------------------------------------------------------------------ 2
    ui.section(2, total, "连接 LunaDash")
    endpoints_from_cli = bool(args.dash_endpoint)
    if endpoints_from_cli:
        try:
            endpoints = core.parse_endpoint_list(args.dash_endpoint, DEFAULT_PORT)
        except ValueError as exc:
            raise InstallError(f"--dash-endpoint: {exc}") from exc
    else:
        endpoints = _side_endpoints(ui, sidecar)
    default_direction = _side_str(sidecar, "direction")
    if args.dial is False:
        default_direction = "panel"
    elif args.dial is True:
        default_direction = "agent"
    if default_direction not in ("agent", "panel", "both"):
        default_direction = "agent"

    direction = ui.choose(
        "拨号方向",
        [
            (
                "agent",
                "子机主动连接面板",
                "子机可访问面板；面板节点可设为仅入站，端点留空。适合子机无公网 IP。",
            ),
            (
                "panel",
                "仅等待面板拨入",
                "子机不主动拨号；面板必须能访问本机 LCHP 端口。适合子机有固定/公网地址。",
            ),
            (
                "both",
                "双向拨号",
                "双方都有可达地址，任一方恢复后即可重连，推荐有公网地址时使用。",
            ),
        ],
        default_direction,
    )

    required_endpoints = direction in ("agent", "both")
    if direction in ("panel", "both") and listen in ("127.0.0.1", "localhost", "::1"):
        ui.warn("监听地址是回环地址，面板无法主动拨入；请改用 0.0.0.0/局域网地址，或切换为子机主动拨号。")
    def _validate_endpoint_text(value: str) -> str | None:
        if not value.strip():
            return "至少填写一个面板端点，例如 10.0.0.5:17890" if required_endpoints else None
        _, problem = core.split_endpoints(value)
        return problem

    endpoint_text = ui.ask(
        "面板 LCHP 端点（host:port，多个用逗号分隔）" + ("" if required_endpoints else "（可留空）"),
        ", ".join(endpoints),
        validator=_validate_endpoint_text,
        allow_empty=not required_endpoints,
    )
    endpoints, _ = core.split_endpoints(endpoint_text, DEFAULT_PORT)

    dash_node_id = ui.ask(
        "面板节点 ID（LunaConn 页顶部显示）",
        args.dash_node_id or _side_str(sidecar, "dash_node_id"),
        validator=_validate_node_id,
    )

    if args.transports:
        try:
            transport_source = core.parse_transports(args.transports)
        except ValueError as exc:
            raise InstallError(str(exc)) from exc
    else:
        side_transports = [
            item for item in _side_list(sidecar, "transports") if item in ("udp", "tcp")
        ]
        transport_source = side_transports or ["udp", "tcp"]
    if args.transports:
        transports = transport_source
    else:
        transport_default = ",".join(transport_source)
        transport_key = ui.choose(
            "传输优先级",
            [
                ("udp,tcp", "UDP 优先（默认）", "丢包时走可靠 UDP，失败回退 TCP"),
                ("tcp,udp", "TCP 优先", "适合 UDP 被限制的网络"),
            ],
            transport_default if transport_default in ("udp,tcp", "tcp,udp") else "udp,tcp",
        )
        transports = core.parse_transports(transport_key)

    existing_psk = _side_str(sidecar, "psk")
    psk = args.psk or existing_psk
    psk_is_new = bool(args.psk) or not existing_psk
    if psk:
        if len(psk.encode("utf-8")) < 8:
            raise InstallError("现有 PSK 长度不足 8 字符，请重新生成或输入。")
        if args.psk is None and not ui.confirm("保留现有 PSK？（面板侧必须一致）", True):
            psk = _ask_new_psk(ui)
            psk_is_new = True
    else:
        psk = _ask_new_psk(ui)
        psk_is_new = True

    # ------------------------------------------------------------------ 3
    ui.section(3, total, "服务能力")
    ui.info("SSH/RDP 由 agent 在子机本地连接，不需要把 22/3389 暴露给面板。")
    services = _resolve_services(ui, args, sidecar)
    if "ssh" in services:
        ssh_port = ui.ask_int(
            "本机 SSH 端口",
            args.ssh_port or _side_int(sidecar, "ssh_port") or DEFAULT_SSH_PORT,
        )
    else:
        ssh_port = int(args.ssh_port or _side_int(sidecar, "ssh_port") or DEFAULT_SSH_PORT)
    if "rdp" in services:
        rdp_port = ui.ask_int(
            "本机 RDP 端口",
            args.rdp_port or _side_int(sidecar, "rdp_port") or DEFAULT_RDP_PORT,
        )
    else:
        rdp_port = int(args.rdp_port or _side_int(sidecar, "rdp_port") or DEFAULT_RDP_PORT)

    file_roots = _resolve_file_roots(ui, args, sidecar, services)
    if "file" in services and not file_roots:
        remaining = [name for name in services if name != "file"]
        if not remaining:
            raise InstallError(
                "file 服务需要至少一个文件根目录，且不能只启用 file；"
                "请添加 --file-root，或同时启用其他服务。"
            )
        ui.warn("file 服务需要至少一个根目录；已自动从启用的服务中移除 file。")
        services = remaining
    file_write = False
    if "file" in services and not args.file_readonly:
        default_write = sidecar.get("file_write") is not False
        file_write = ui.confirm("允许文件服务写操作（上传/删除）？", default_write)

    # ------------------------------------------------------------------ 4
    ui.section(4, total, "运行环境")
    venv = ui.ask_path(
        "Python 虚拟环境目录",
        Path(args.venv or _side_str(sidecar, "venv") or (repo / ".venv")).expanduser(),
        base=repo,
    )
    install_deps = not args.skip_deps
    if install_deps:
        install_deps = ui.confirm(
            "创建/更新虚拟环境并安装子机依赖（cryptography/PyYAML/psutil）？", True
        )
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

    service_mode = _choose_service_mode(ui, args)
    scope = _resolve_scope(service_mode, args)

    # ------------------------------------------------------------------ 5
    ui.section(5, total, "确认并安装")
    cfg = ClientConfig(
        repo=repo,
        config_path=config_path,
        sidecar_path=sidecar_path,
        node_id=node_id,
        node_name=node_name,
        listen=listen,
        port=port,
        direction=direction,
        dash_node_id=dash_node_id,
        endpoints=endpoints,
        transports=transports,
        psk=psk,
        psk_is_new=psk_is_new,
        services=services,
        ssh_port=ssh_port,
        rdp_port=rdp_port,
        file_roots=file_roots,
        file_write=file_write,
        venv=venv,
        install_deps=install_deps,
        index_url=index_url,
        service_mode=service_mode,
        scope=scope,
        verify=bool(args.verify) if args.verify is not None else ui.confirm(
            "安装完成后启动 agent 做自检？", True
        ),
    )

    _print_summary(ui, cfg)
    if not ui.confirm("确认开始安装？", True):
        raise UserAbort("已取消，未做任何更改")

    if args.dry_run:
        _print_plan(ui, cfg)
        ui.ok("DRY-RUN 完成：未写入任何文件")
        return 0

    _install(ui, cfg)
    _final_report(ui, cfg)
    return 0


# --------------------------------------------------------------------------- #
# collection helpers
# --------------------------------------------------------------------------- #


def _resolve_config_path(raw: str | None, repo: Path) -> Path:
    path = Path(raw).expanduser() if raw else repo / "lunaconn.yaml"
    if not path.is_absolute():
        path = repo / path
    path = path.resolve()
    if path.exists() and path.is_dir():
        raise InstallError(f"配置文件路径是目录：{path}")
    return path


def _sidecar_path(config_path: Path) -> Path:
    return config_path.with_name(config_path.stem + ".installer.json")


def _load_sidecar(ui: UI, path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        ui.warn(f"无法读取安装状态 {path}：{exc}（将按新安装处理）")
        return {}
    if not isinstance(data, dict):
        ui.warn(f"安装状态格式无效：{path}")
        return {}
    return data


def _side_str(sidecar: dict[str, Any], key: str) -> str | None:
    value = sidecar.get(key)
    return value if isinstance(value, str) and value else None


def _side_int(sidecar: dict[str, Any], key: str) -> int | None:
    value = sidecar.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 1 <= value <= 65535:
        return value
    return None


def _side_list(sidecar: dict[str, Any], key: str) -> list[str]:
    value = sidecar.get(key)
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return []


def _side_endpoints(ui: UI, sidecar: dict[str, Any]) -> list[str]:
    values = _side_list(sidecar, "endpoints")
    try:
        return core.parse_endpoint_list(values, DEFAULT_PORT)
    except ValueError as exc:
        if values:
            ui.warn(f"忽略安装状态中无效的端点：{exc}")
        return []

def _default_node_name() -> str:
    try:
        name = socket.gethostname().strip()
    except OSError:
        name = ""
    return name or "lunaconn"


def _validate_node_id(value: str) -> str | None:
    value = value.strip()
    if len(value) < 8:
        return "节点 ID 至少 8 个字符（建议使用 UUID）"
    if len(value) > 64:
        return "节点 ID 不能超过 64 个字符"
    if any(char.isspace() for char in value):
        return "节点 ID 不能包含空白"
    return None


def _validate_node_name(value: str) -> str | None:
    value = value.strip()
    if not value:
        return "节点名称不能为空"
    if len(value) > 128:
        return "节点名称不能超过 128 个字符"
    return None


def _validate_index_url(value: str) -> str | None:
    if not value:
        return None
    if not value.startswith(("http://", "https://", "file:")):
        return "镜像地址需以 http://、https:// 或 file: 开头"
    return None


def _resolve_services(ui: UI, args: Any, sidecar: dict[str, Any]) -> list[str]:
    if args.services:
        try:
            return core.parse_services(args.services, ALLOWED_SERVICES)
        except ValueError as exc:
            raise InstallError(str(exc)) from exc
    defaults = _side_list(sidecar, "services")
    defaults = [name for name in ALLOWED_SERVICES if name in set(defaults)] or list(
        ALLOWED_SERVICES
    )
    return ui.choose_many("启用的服务", SERVICE_OPTIONS, defaults)


def _ask_new_psk(ui: UI) -> str:
    mode = ui.choose(
        "PSK 生成方式",
        [
            ("generate", "自动生成随机 PSK（推荐）", "32 字节 URL-safe 随机值"),
            ("input", "手动输入", "长度至少 8，建议 32 字符以上"),
        ],
        "generate",
    )
    if mode == "generate":
        psk = secrets.token_urlsafe(32)
        ui.info("已生成随机 PSK；安装完成后会显示，也可在配置文件中查看。")
        return psk
    return ui.ask_secret("LCHP PSK", confirm=True, min_len=8)


def _resolve_file_roots(
    ui: UI, args: Any, sidecar: dict[str, Any], services: list[str]
) -> list[str]:
    if args.file_root:
        roots = [str(Path(item).expanduser().resolve()) for item in args.file_root if str(item).strip()]
    else:
        roots = [
            str(Path(item).expanduser().resolve())
            for item in _side_list(sidecar, "file_roots")
            if str(item).strip()
        ]
    for root in roots:
        if not Path(root).exists():
            ui.warn(f"文件根目录当前不存在：{root}")

    if "file" not in services:
        return roots

    if not ui.assume_yes:
        if roots:
            ui.info("当前文件根目录：")
            for root in roots:
                ui.detail(root)
            if not ui.confirm("保留这些文件根目录？", True):
                roots = []
        while True:
            raw = ui.ask(
                "添加文件根目录（直接回车结束）",
                allow_empty=True,
                default="",
            ).strip()
            if not raw:
                break
            new_root = str(Path(raw).expanduser().resolve())
            if new_root in roots:
                ui.warn("该目录已存在")
                continue
            if not Path(new_root).exists():
                ui.warn(f"目录当前不存在：{new_root}（仍会写入配置）")
            roots.append(new_root)
    return roots



def _choose_service_mode(ui: UI, args: Any) -> str:
    if os.name == "nt":
        if args.service is True:
            return "task"
        if args.service is False or ui.assume_yes:
            return "none"
        return ui.choose(
            "是否注册登录自启计划任务？",
            [
                ("none", "仅生成脚本", "稍后可手动运行 deploy\\install-agent-task.ps1"),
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
    options.append(("system", "安装为系统服务", "开机即启动；没有 root 时只生成文件"))
    default = args.service_scope or "none"
    return ui.choose("是否安装并启用 systemd 服务？", options, default)


def _resolve_scope(service_mode: str, args: Any) -> str:
    if service_mode in ("user", "system"):
        return service_mode
    if args.service_scope:
        return args.service_scope
    return "system" if core.is_admin() else "user"


# --------------------------------------------------------------------------- #
# rendering / execution
# --------------------------------------------------------------------------- #


def _y(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _yaml_list(values: Iterable[str]) -> str:
    return "[" + ", ".join(_y(item) for item in values) + "]"


def render_agent_yaml(cfg: ClientConfig) -> str:
    lines = [
        "# LunaConn agent configuration (generated by install.py).",
        f"# Generated: {core.now_stamp()}",
        "# 本文件包含 LCHP PSK，请勿提交到版本库或发送给无关人员。",
        "",
        "node:",
        f"  id: {_y(cfg.node_id)}",
        f"  name: {_y(cfg.node_name)}",
        f"  listen: {_y(cfg.listen)}",
        f"  port: {cfg.port}",
        "",
        "dash:",
        f"  node_id: {_y(cfg.dash_node_id)}",
        '  name: "lunadash"',
        f"  endpoints: {_yaml_list(cfg.endpoints)}",
        f"  transports: {_yaml_list(cfg.transports)}",
        f"  psk: {_y(cfg.psk)}",
        f"  services: {_yaml_list(cfg.services)}",
        "  retry_interval: 10",
        "  connect_timeout: 8",
        "  keepalive: 5",
        "  enabled: true",
        f"  dial: {'true' if cfg.direction in ('agent', 'both') else 'false'}",
        "",
        "services:",
        f"  enabled: {_yaml_list(cfg.services)}",
        '  ssh_host: "127.0.0.1"',
        f"  ssh_port: {cfg.ssh_port}",
        '  rdp_host: "127.0.0.1"',
        f"  rdp_port: {cfg.rdp_port}",
        "  status_interval: 5",
        f"  file_roots: {_yaml_list(cfg.file_roots)}",
        f"  file_write: {'true' if cfg.file_write else 'false'}",
        "",
        "retry_interval: 10",
        "",
    ]
    return "\n".join(lines)


def _render_sidecar(cfg: ClientConfig) -> str:
    payload = {
        "installer_version": "1.0.0",
        "generated_at": core.now_stamp(),
        "node_id": cfg.node_id,
        "node_name": cfg.node_name,
        "listen": cfg.listen,
        "port": cfg.port,
        "direction": cfg.direction,
        "dash_node_id": cfg.dash_node_id,
        "endpoints": cfg.endpoints,
        "transports": cfg.transports,
        "psk": cfg.psk,
        "services": cfg.services,
        "ssh_port": cfg.ssh_port,
        "rdp_port": cfg.rdp_port,
        "file_roots": cfg.file_roots,
        "file_write": cfg.file_write,
        "venv": str(cfg.venv),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _print_summary(ui: UI, cfg: ClientConfig) -> None:
    service = {
        "none": "仅生成服务文件",
        "user": "systemd 用户服务",
        "system": "systemd 系统服务",
        "task": "Windows 登录自启计划任务",
    }.get(cfg.service_mode, cfg.service_mode)
    dial = "子机主动拨号" if cfg.direction == "agent" else (
        "仅等待面板拨入" if cfg.direction == "panel" else "双向拨号"
    )
    ui.summary(
        "安装摘要",
        [
            ("节点 ID", cfg.node_id),
            ("节点名称", cfg.node_name),
            ("监听", core.format_host_port(cfg.listen, cfg.port) + " (TCP+UDP)"),
            ("拨号方式", dial),
            ("面板节点", cfg.dash_node_id),
            ("面板端点", core.human_list(cfg.endpoints)),
            ("传输", ", ".join(cfg.transports)),
            ("PSK", "新生成" if cfg.psk_is_new else "保留现有值（已隐藏）"),
            ("服务", ", ".join(cfg.services)),
            ("SSH/RDP", f"{cfg.ssh_port} / {cfg.rdp_port}"),
            ("文件根目录", core.human_list(cfg.file_roots)),
            ("文件可写", core.fmt_bool(cfg.file_write)),
            ("配置文件", cfg.config_path),
            ("虚拟环境", cfg.venv),
            ("安装依赖", core.fmt_bool(cfg.install_deps)),
            ("自启动", service),
            ("启动自检", core.fmt_bool(cfg.verify)),
        ],
    )


def _print_plan(ui: UI, cfg: ClientConfig) -> None:
    python = core.venv_python(cfg.venv)
    lines = [
        f"写入 {cfg.config_path}（权限 600，包含 PSK）",
        f"写入安装状态 {cfg.sidecar_path}（用于下次更新时保留 node_id/PSK）",
    ]
    if cfg.config_path.exists() or cfg.sidecar_path.exists():
        lines.append(f"原配置备份到 {cfg.repo / 'deploy' / 'backups'}")
    if cfg.install_deps:
        lines.append(f"创建/复用虚拟环境 {cfg.venv}，安装 requirements-agent.txt")
    lines.append(f"生成启动/服务文件到 {cfg.repo / 'deploy'}")
    if cfg.service_mode != "none":
        lines.append(f"注册/启用自启动：{cfg.service_mode}")
    if cfg.verify:
        lines.append("启动 agent 10 秒，等待 LCHP 监听/连接日志")
    lines.append(f"手动启动：{python} {cfg.repo / 'agents' / 'lunaconn_agent.py'} --config {cfg.config_path}")
    for line in lines:
        ui.detail(f"- {line}")


def _install(ui: UI, cfg: ClientConfig) -> None:
    deploy = cfg.repo / "deploy"
    backup_dir = deploy / "backups"
    for path in (cfg.config_path, cfg.sidecar_path):
        if path.exists():
            saved = core.backup_file(path, backup_dir)
            if saved:
                ui.info(f"已备份：{saved}")

    cfg.config_path.parent.mkdir(parents=True, exist_ok=True)
    core.write_text(cfg.config_path, render_agent_yaml(cfg), mode=0o600)
    core.write_text(cfg.sidecar_path, _render_sidecar(cfg), mode=0o600)
    ui.ok(f"已写入配置：{cfg.config_path}")
    ui.ok(f"已写入安装状态：{cfg.sidecar_path}")

    if cfg.install_deps:
        try:
            python = core.ensure_venv(
                ui,
                cfg.repo,
                cfg.venv,
                install_deps=True,
                agent=True,
                index_url=cfg.index_url,
            )
        except InstallError:
            ui.error("依赖安装失败；配置文件已写入，修复网络或 Python 后可重新运行。")
            raise
    else:
        python = core.venv_python(cfg.venv)
        if not python.exists():
            ui.warn(f"虚拟环境不存在：{python}（服务/自检将无法启动）")

    assets = service_assets.write_agent_assets(
        cfg.repo,
        cfg.config_path,
        python,
        scope=cfg.scope,
        user=core.current_user(),
    )
    ui.ok(f"已生成启动/服务文件：{assets.deploy_dir}")

    registered = False
    if cfg.service_mode != "none":
        registered = service_assets.register_service(
            ui, assets, cfg.scope
        )
    cfg.service_registered = registered
    if not registered and cfg.service_mode != "none":
        ui.warn("自启动服务未启用；可使用生成的脚本手动安装。")

    if cfg.verify:
        _verify(ui, cfg, python)





def _verify(ui: UI, cfg: ClientConfig, python: Path) -> bool:
    if not python.exists():
        ui.warn("跳过自检：虚拟环境 Python 不存在。")
        return False
    check_code = (
        "import sys, yaml\n"
        "from app import lchp\n"
        "with open(sys.argv[1], encoding='utf-8') as handle:\n"
        "    data = yaml.safe_load(handle)\n"
        "assert data['node']['id'] and data['dash']['node_id']\n"
        "print('config-ok')\n"
    )
    rc, _ = core.run(
        ui,
        [str(python), "-c", check_code, str(cfg.config_path)],
        cwd=cfg.repo,
        timeout=60,
        check=False,
    )
    if rc != 0:
        ui.warn("配置校验失败：无法导入 app.lchp 或解析 YAML。")
        return False
    ui.ok("配置校验通过（YAML + app.lchp 导入）")

    if not core.port_available(cfg.listen, cfg.port) or not core.port_available(
        cfg.listen, cfg.port, udp=True
    ):
        ui.warn("监听端口已被占用，跳过启动自检（可能已有 agent 在运行）。")
        return True

    env = os.environ.copy()
    env.update({"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"})
    command = [
        str(python),
        str(cfg.repo / "agents" / "lunaconn_agent.py"),
        "--config",
        str(cfg.config_path),
        "--log-level",
        "INFO",
    ]
    ui.info("启动自检：临时运行 agent 约 10 秒 ...")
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
        return False

    output = ""
    try:
        try:
            output, _ = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                output, _ = process.communicate(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                output, _ = process.communicate()
    finally:
        if process.poll() is None:
            process.kill()

    listening = "listening on" in output
    connected = "connected over" in output
    if listening and connected:
        ui.ok("自检通过：agent 已启动并连上面板。")
        return True
    if listening:
        ui.ok("自检通过：agent 已启动；尚未连上面板（会自动重试）。")
        return True
    ui.warn("自检失败：未观察到 LCHP 监听日志。")
    tail = core.tail_text(output, 25)
    if tail:
        ui.detail(tail)
    return False


def _final_report(ui: UI, cfg: ClientConfig) -> None:
    start_script = (
        cfg.repo / "deploy" / "start-agent.bat"
        if os.name == "nt"
        else cfg.repo / "deploy" / "start-agent.sh"
    )
    ui.blank()
    ui.ok("子机安装完成")
    rows: list[tuple[str, object]] = [
        ("节点 ID", cfg.node_id),
        ("节点名称", cfg.node_name),
        ("配置文件", cfg.config_path),
        ("监听", f"{cfg.listen}:{cfg.port}"),
        ("服务", ", ".join(cfg.services)),
        ("启动脚本", start_script),
    ]
    ui.summary("安装信息", rows)
    if cfg.psk_is_new:
        ui.kv("PSK", cfg.psk, log_value="<已隐藏>")
    else:
        ui.kv("PSK", "保留现有值（见配置文件）")

    ui.blank()
    ui.info("在 LunaDash → LunaConn 页添加节点时填写：")
    ui.kv("node_id", cfg.node_id)
    ui.kv("name", cfg.node_name)
    ui.kv("服务", ", ".join(cfg.services))
    if cfg.direction == "agent":
        ui.kv("面板主动拨号", "否（仅入站）")
        ui.kv("面板端点", "留空")
        ui.detail("子机主动连面板，因此面板节点不需要填写子机地址。")
    else:
        ui.kv("面板主动拨号", "是")
        reachable = cfg.listen
        if reachable in ("0.0.0.0", "::", "[::]"):
            reachable = "<子机可达 IP>"
        ui.kv("面板端点", core.format_host_port(reachable, cfg.port))
        ui.detail("面板需要能访问子机的 LCHP 端口。")
    if cfg.psk_is_new:
        ui.detail("PSK 已显示在上方；请粘贴到面板节点中（只显示本次）。")
    else:
        ui.detail("PSK 保留原值，请从配置文件读取或继续使用面板中的现有值。")

    ui.blank()
    ui.info("下一步：")
    if cfg.service_mode != "none" and cfg.service_registered:
        if cfg.service_mode == "task":
            ui.detail("1. 计划任务已注册；重新登录 Windows 后自动启动。")
        else:
            ui.detail("1. 服务已配置；用 systemctl status 查看运行状态。")
    elif cfg.service_mode != "none":
        ui.detail("1. 自启动未启用；请按上文提示手动安装 deploy/ 下的服务脚本。")
    else:
        ui.detail(f"1. 启动 agent：{start_script}")
        if os.name != "nt":
            ui.detail(f"   或：bash {start_script}")
    ui.detail("2. 如果子机需要被面板拨入，请在防火墙放行 LCHP 端口 TCP+UDP。")
    if os.name == "nt":
        ui.detail(
            f'   New-NetFirewallRule -DisplayName "LunaConn {cfg.port}" '
            f"-Direction Inbound -Protocol TCP -LocalPort {cfg.port} -Action Allow"
        )
        ui.detail(
            f'   New-NetFirewallRule -DisplayName "LunaConn {cfg.port} UDP" '
            f"-Direction Inbound -Protocol UDP -LocalPort {cfg.port} -Action Allow"
        )
    else:
        ui.detail(f"   sudo ufw allow {cfg.port}/tcp && sudo ufw allow {cfg.port}/udp")
    ui.detail("3. 在面板刷新 LunaConn 状态，peer 变为已连接后即可使用远程桌面/SSH/文件。")


