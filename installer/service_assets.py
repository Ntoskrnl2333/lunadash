"""Generate and (optionally) install autostart assets for panel and agent."""

from __future__ import annotations

import os
import platform
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from . import core
from .errors import InstallError
from .ui import UI


@dataclass
class ServiceAssets:
    deploy_dir: Path
    start_script: Path
    log_path: Path
    unit_path: Path | None = None
    unit_name: str | None = None
    unit_text: str | None = None
    unit_scope: str = "user"
    install_script: Path | None = None
    uninstall_script: Path | None = None
    task_install: Path | None = None
    task_uninstall: Path | None = None
    nssm_install: Path | None = None
    nssm_uninstall: Path | None = None
    extra: dict[str, Path] = field(default_factory=dict)

    def files(self) -> list[Path]:
        items = [
            self.start_script,
            self.unit_path,
            self.install_script,
            self.uninstall_script,
            self.task_install,
            self.task_uninstall,
            self.nssm_install,
            self.nssm_uninstall,
        ]
        items.extend(self.extra.values())
        return [item for item in items if item is not None]


# --------------------------------------------------------------------------- #
# renderers
# --------------------------------------------------------------------------- #


def _systemd_quote(value: object) -> str:
    text = str(value)
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def _sh_quote(value: object) -> str:
    return shlex.quote(str(value))


def _bat_quote(value: object) -> str:
    return '"' + str(value) + '"'


def _win_arg(value: object) -> str:
    text = str(value)
    return f'"{text}"' if any(char in text for char in (" ", "\t")) else text


def render_systemd_unit(
    *,
    unit_name: str,
    description: str,
    exec_args: Sequence[str],
    working_dir: Path,
    scope: str,
    user: str | None = None,
) -> str:
    lines = [
        "[Unit]",
        f"Description={description}",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f"WorkingDirectory={_systemd_quote(working_dir)}",
        "Environment=PYTHONUNBUFFERED=1",
    ]
    if scope == "system" and user and user != "root":
        lines.append(f"User={user}")
    lines.append("ExecStart=" + " ".join(_systemd_quote(arg) for arg in exec_args))
    lines.extend(
        [
            "Restart=always",
            "RestartSec=5",
            "TimeoutStopSec=20",
            "",
            "[Install]",
            "WantedBy=" + ("multi-user.target" if scope == "system" else "default.target"),
            "",
        ]
    )
    return "\n".join(lines)


def render_linux_install_script(unit_name: str, scope: str) -> str:
    if scope == "system":
        return (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'HERE="$(cd "$(dirname "$0")" && pwd)"\n'
            'if [[ "${EUID}" -ne 0 ]]; then\n'
            '  echo "需要 root 权限，请使用: sudo bash $0" >&2\n'
            "  exit 1\n"
            "fi\n"
            f'install -m 644 "$HERE/{unit_name}" "/etc/systemd/system/{unit_name}"\n'
            "systemctl daemon-reload\n"
            f"systemctl enable --now {unit_name}\n"
            f"systemctl --no-pager --full status {unit_name} | head -n 20 || true\n"
        )
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'HERE="$(cd "$(dirname "$0")" && pwd)"\n'
        'DEST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"\n'
        f'mkdir -p "$DEST"\n'
        f'install -m 644 "$HERE/{unit_name}" "$DEST/{unit_name}"\n'
        "systemctl --user daemon-reload\n"
        f"systemctl --user enable --now {unit_name}\n"
        f"systemctl --user --no-pager --full status {unit_name} | head -n 20 || true\n"
        'echo "提示: 注销后仍需运行可执行 loginctl enable-linger $USER"\n'
    )


def render_linux_uninstall_script(unit_name: str, scope: str) -> str:
    if scope == "system":
        return (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'if [[ "${EUID}" -ne 0 ]]; then\n'
            '  echo "需要 root 权限，请使用: sudo bash $0" >&2\n'
            "  exit 1\n"
            "fi\n"
            f"systemctl disable --now {unit_name} || true\n"
            f"rm -f \"/etc/systemd/system/{unit_name}\"\n"
            "systemctl daemon-reload\n"
            f'echo "[OK] 已移除 {unit_name}（数据与配置未删除）"\n'
        )
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'DEST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"\n'
        f"systemctl --user disable --now {unit_name} || true\n"
        f'rm -f "$DEST/{unit_name}"\n'
        "systemctl --user daemon-reload\n"
        f'echo "[OK] 已移除 {unit_name}（数据与配置未删除）"\n'
    )


def render_sh_start(title: str, working_dir: Path, exec_args: Sequence[str]) -> str:
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"# {title}\n"
        f"cd {_sh_quote(working_dir)}\n"
        "exec " + " ".join(_sh_quote(arg) for arg in exec_args) + "\n"
    )


def render_bat_start(
    title: str,
    working_dir: Path,
    exec_args: Sequence[str],
    log_path: Path,
) -> str:
    lines = [
        "@echo off",
        "setlocal",
        f"title {title}",
        f"cd /d {_bat_quote(working_dir)}",
        f'if not exist {_bat_quote(log_path.parent)} mkdir {_bat_quote(log_path.parent)}',
        " ".join(_bat_quote(arg) for arg in exec_args)
        + f" >> {_bat_quote(log_path)} 2>&1",
    ]
    return "\r\n".join(lines) + "\r\n"


def render_vbs(launcher: Path) -> str:
    return (
        "' generated by install.py - hidden console launcher\n"
        "Set shell = CreateObject(\"WScript.Shell\")\n"
        f"shell.Run Chr(34) & {_bat_quote(launcher)} & Chr(34), 0, False\n"
    )


def render_task_install_ps1(task_name: str, launcher_name: str) -> str:
    return (
        "$ErrorActionPreference = \"Stop\"\n"
        f"$taskName = {_ps_quote(task_name)}\n"
        f"$launcher = Join-Path $PSScriptRoot {_ps_quote(launcher_name)}\n"
        "if (-not (Test-Path $launcher)) { throw \"Launcher not found: $launcher\" }\n"
        "$action = New-ScheduledTaskAction -Execute \"wscript.exe\" -Argument ('\"' + $launcher + '\"')\n"
        "$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME\n"
        "Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Force | Out-Null\n"
        "Write-Host \"[OK] Registered scheduled task $taskName (starts at logon)\"\n"
    )


def render_task_uninstall_ps1(task_name: str) -> str:
    return (
        "$ErrorActionPreference = \"Stop\"\n"
        f"$taskName = {_ps_quote(task_name)}\n"
        "Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue\n"
        "Write-Host \"[OK] Removed scheduled task $taskName (data and config kept)\"\n"
    )


def render_nssm_install_ps1(
    service_name: str,
    python: Path,
    exec_args: Sequence[str],
    working_dir: Path,
    log_path: Path,
) -> str:
    argument_line = " ".join(_win_arg(arg) for arg in exec_args)
    lines = [
        "$ErrorActionPreference = \"Stop\"",
        f"$service = {_ps_quote(service_name)}",
        "if (-not (Get-Command nssm -ErrorAction SilentlyContinue)) { throw \"nssm not found in PATH\" }",
        "$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)",
        "if (-not $isAdmin) { throw \"Run this script as Administrator\" }",
        "& nssm status $service *> $null",
        "if ($LASTEXITCODE -eq 0) { throw \"Service already exists; run the uninstall script first\" }",
        f"$python = {_ps_quote(str(python))}",
        f"$argLine = {_ps_quote(argument_line)}",
        "& nssm install $service $python $argLine",
        "if ($LASTEXITCODE -ne 0) { throw \"nssm install failed\" }",
        f"& nssm set $service AppDirectory {_ps_quote(str(working_dir))}",
        f"& nssm set $service AppStdout {_ps_quote(str(log_path))}",
        f"& nssm set $service AppStderr {_ps_quote(str(log_path))}",
        "& nssm set $service AppRotateFiles 1",
        "& nssm set $service Start SERVICE_AUTO_START",
        "& nssm start $service",
        "if ($LASTEXITCODE -ne 0) { throw \"Service failed to start; check Event Viewer\" }",
        "Write-Host \"[OK] Installed and started Windows service $service\"",
    ]
    return "\n".join(lines) + "\n"


def render_nssm_uninstall_ps1(service_name: str) -> str:
    lines = [
        "$ErrorActionPreference = \"Stop\"",
        f"$service = {_ps_quote(service_name)}",
        "if (-not (Get-Command nssm -ErrorAction SilentlyContinue)) { throw \"nssm not found in PATH\" }",
        "$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)",
        "if (-not $isAdmin) { throw \"Run this script as Administrator\" }",
        "& nssm stop $service",
        "& nssm remove $service confirm",
        "if ($LASTEXITCODE -ne 0) { throw \"nssm remove failed\" }",
        "Write-Host \"[OK] Removed Windows service $service (data and config kept)\"",
    ]
    return "\n".join(lines) + "\n"


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


# --------------------------------------------------------------------------- #
# writers
# --------------------------------------------------------------------------- #


def write_server_assets(
    repo: Path,
    data_dir: Path,
    python: Path,
    *,
    scope: str,
    user: str,
) -> ServiceAssets:
    deploy = repo / "deploy"
    log_path = data_dir / "logs" / "panel.log"
    server_args = [str(python), "-m", "app.main"]
    if os.name == "nt":
        start = deploy / "start-panel.bat"
        core.write_text(start, render_bat_start("LunaDash panel", repo, server_args, log_path), crlf=True)
        launcher = deploy / "run-hidden-panel.vbs"
        core.write_text(launcher, render_vbs(start), crlf=True)
        task_install = deploy / "install-task.ps1"
        task_uninstall = deploy / "uninstall-task.ps1"
        core.write_text(task_install, render_task_install_ps1("LunaDashPanel", launcher.name))
        core.write_text(task_uninstall, render_task_uninstall_ps1("LunaDashPanel"))
        nssm_install = deploy / "nssm-install-panel.ps1"
        nssm_uninstall = deploy / "nssm-uninstall-panel.ps1"
        core.write_text(
            nssm_install,
            render_nssm_install_ps1("LunaDashPanel", python, server_args[1:], repo, log_path),
        )
        core.write_text(
            nssm_uninstall, render_nssm_uninstall_ps1("LunaDashPanel")
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        return ServiceAssets(
            deploy_dir=deploy,
            start_script=start,
            log_path=log_path,
            task_install=task_install,
            task_uninstall=task_uninstall,
            nssm_install=nssm_install,
            nssm_uninstall=nssm_uninstall,
            extra={"launcher": launcher},
        )

    start = deploy / "start-panel.sh"
    core.write_text(start, render_sh_start("LunaDash panel", repo, server_args), mode=0o755)
    assets = ServiceAssets(deploy_dir=deploy, start_script=start, log_path=log_path)
    if platform.system() == "Linux":
        unit_name = "lunadash.service"
        unit_text = render_systemd_unit(
            unit_name=unit_name,
            description="LunaDash server panel",
            exec_args=server_args,
            working_dir=repo,
            scope=scope,
            user=user,
        )
        unit_path = deploy / unit_name
        core.write_text(unit_path, unit_text, mode=0o644)
        install_script = deploy / "install-service.sh"
        uninstall_script = deploy / "uninstall-service.sh"
        core.write_text(install_script, render_linux_install_script(unit_name, scope), mode=0o755)
        core.write_text(
            uninstall_script, render_linux_uninstall_script(unit_name, scope), mode=0o755
        )
        assets.unit_name = unit_name
        assets.unit_path = unit_path
        assets.unit_text = unit_text
        assets.unit_scope = scope
        assets.install_script = install_script
        assets.uninstall_script = uninstall_script
    return assets


def write_agent_assets(
    repo: Path,
    config_path: Path,
    python: Path,
    *,
    scope: str,
    user: str,
) -> ServiceAssets:
    deploy = repo / "deploy"
    log_path = repo / "data" / "logs" / "agent.log"
    agent_args = [str(python), str(repo / "agents" / "lunaconn_agent.py"), "--config", str(config_path)]
    if os.name == "nt":
        start = deploy / "start-agent.bat"
        core.write_text(start, render_bat_start("LunaConn agent", repo, agent_args, log_path), crlf=True)
        launcher = deploy / "run-hidden-agent.vbs"
        core.write_text(launcher, render_vbs(start), crlf=True)
        task_install = deploy / "install-agent-task.ps1"
        task_uninstall = deploy / "uninstall-agent-task.ps1"
        core.write_text(task_install, render_task_install_ps1("LunaConnAgent", launcher.name))
        core.write_text(task_uninstall, render_task_uninstall_ps1("LunaConnAgent"))
        nssm_install = deploy / "nssm-install-agent.ps1"
        nssm_uninstall = deploy / "nssm-uninstall-agent.ps1"
        core.write_text(
            nssm_install,
            render_nssm_install_ps1("LunaConnAgent", python, agent_args[1:], repo, log_path),
        )
        core.write_text(
            nssm_uninstall, render_nssm_uninstall_ps1("LunaConnAgent")
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        return ServiceAssets(
            deploy_dir=deploy,
            start_script=start,
            log_path=log_path,
            task_install=task_install,
            task_uninstall=task_uninstall,
            nssm_install=nssm_install,
            nssm_uninstall=nssm_uninstall,
            extra={"launcher": launcher},
        )

    start = deploy / "start-agent.sh"
    core.write_text(start, render_sh_start("LunaConn agent", repo, agent_args), mode=0o755)
    assets = ServiceAssets(deploy_dir=deploy, start_script=start, log_path=log_path)
    if platform.system() == "Linux":
        unit_name = "lunaconn-agent.service"
        unit_text = render_systemd_unit(
            unit_name=unit_name,
            description="LunaConn agent for LunaDash",
            exec_args=agent_args,
            working_dir=repo,
            scope=scope,
            user=user,
        )
        unit_path = deploy / unit_name
        core.write_text(unit_path, unit_text, mode=0o644)
        install_script = deploy / "install-agent-service.sh"
        uninstall_script = deploy / "uninstall-agent-service.sh"
        core.write_text(install_script, render_linux_install_script(unit_name, scope), mode=0o755)
        core.write_text(
            uninstall_script, render_linux_uninstall_script(unit_name, scope), mode=0o755
        )
        assets.unit_name = unit_name
        assets.unit_path = unit_path
        assets.unit_text = unit_text
        assets.unit_scope = scope
        assets.install_script = install_script
        assets.uninstall_script = uninstall_script
    return assets


# --------------------------------------------------------------------------- #
# install / enable
# --------------------------------------------------------------------------- #


def register_service(ui: UI, assets: ServiceAssets, scope: str) -> bool:
    """Install and enable the generated autostart unit/task."""
    if os.name == "nt":
        return _register_task(ui, assets)
    if platform.system() != "Linux":
        ui.warn("当前平台未提供自动注册服务；请使用生成的启动脚本。")
        return False
    return _register_systemd(ui, assets, scope)


def _register_task(ui: UI, assets: ServiceAssets) -> bool:
    if assets.task_install is None:
        ui.warn("未生成计划任务注册脚本。")
        return False
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        ui.warn(f"未找到 PowerShell；请手动运行：{assets.task_install}")
        return False
    rc, _ = core.run(
        ui,
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(assets.task_install)],
        cwd=assets.deploy_dir,
        check=False,
    )
    if rc == 0:
        ui.ok("已注册登录自启计划任务")
        return True
    ui.warn(f"计划任务注册失败；可稍后右键以 PowerShell 运行 {assets.task_install}")
    return False


def _register_systemd(ui: UI, assets: ServiceAssets, scope: str) -> bool:
    if assets.unit_name is None or assets.unit_text is None:
        ui.warn("未生成 systemd 单元文件。")
        return False
    if not core.systemd_available():
        ui.warn("当前系统没有运行 systemd；请使用生成的启动脚本。")
        return False
    if scope == "system":
        if not core.is_admin():
            ui.warn(
                "安装系统服务需要 root；已生成文件，请稍后执行："
                f"sudo bash {assets.install_script}"
            )
            return False
        target = Path("/etc/systemd/system") / assets.unit_name
    else:
        target = Path.home() / ".config" / "systemd" / "user" / assets.unit_name
    try:
        core.write_text(target, assets.unit_text, mode=0o644)
    except InstallError as exc:
        ui.warn(str(exc))
        return False
    command_prefix = ["systemctl"] if scope == "system" else ["systemctl", "--user"]
    rc, _ = core.run(ui, [*command_prefix, "daemon-reload"], cwd=assets.deploy_dir, check=False)
    if rc != 0:
        ui.warn(f"systemctl daemon-reload 失败；请手动执行：{' '.join(command_prefix)} daemon-reload")
        return False
    rc, _ = core.run(
        ui, [*command_prefix, "enable", "--now", assets.unit_name], cwd=assets.deploy_dir, check=False
    )
    if rc != 0:
        ui.warn(
            f"启用 {assets.unit_name} 失败。可手动执行："
            f"{' '.join(command_prefix)} enable --now {assets.unit_name}"
        )
        if scope == "user":
            ui.detail("如果提示无法连接用户总线，请先执行: loginctl enable-linger $USER")
        return False
    ui.ok(f"已安装并启动 {assets.unit_name}（{scope} 范围）")
    return True
