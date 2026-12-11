"""Installer tests: dotenv, config generation, dry-run and update flows.

Run directly (the project virtualenv has PyYAML):
    .venv\\Scripts\\python.exe scripts\\test_installer.py

The tests never touch the repository's own .env, deploy/ or data/ directories:
every install runs against a throw-away project tree.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if not sys.stdout.isatty():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - only on a bare interpreter
    yaml = None  # type: ignore

from app.envfile import dump_env, load_env_file, parse_env  # noqa: E402
from installer import client, core, service_assets  # noqa: E402
from installer.cli import main as installer_main  # noqa: E402

PASSED = 0


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def ok(name: str) -> None:
    global PASSED
    PASSED += 1
    print(f"[ok] {name}")


def run_cli(args: list[str]) -> tuple[int, str]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        code = installer_main(args)
    return code, buffer.getvalue()


def make_repo(root: Path, name: str = "repo") -> Path:
    repo = root / name
    (repo / "app" / "lchp").mkdir(parents=True)
    (repo / "agents").mkdir()
    (repo / "scripts").mkdir()
    (repo / "static").mkdir()
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "app" / "main.py").write_text("", encoding="utf-8")
    (repo / "app" / "config.py").write_text("", encoding="utf-8")
    (repo / "app" / "lchp" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "agents" / "lunaconn_agent.py").write_text("", encoding="utf-8")
    (repo / "scripts" / "download_vendor.py").write_text("", encoding="utf-8")
    (repo / "requirements.txt").write_text("", encoding="utf-8")
    (repo / "requirements-agent.txt").write_text("", encoding="utf-8")
    return repo


def read_env(path: Path) -> dict[str, str]:
    return parse_env(path.read_text(encoding="utf-8-sig"))


# --------------------------------------------------------------------------- #
# dotenv
# --------------------------------------------------------------------------- #


def test_envfile(root: Path) -> None:
    values = {
        "PLAIN": "value",
        "SPACED": "two words",
        "QUOTED": 'he said "hi"',
        "BACKSLASH": r"C:\Users\35150\data",
        "HASH": "a # not a comment",
        "MULTILINE": "line1\nline2",
        "UNICODE": "服务器",
        "EMPTY": "",
    }
    text = dump_env(values, header="header line\nsecond line")
    check(parse_env(text) == values, "dump_env/parse_env round-trip failed")
    check(parse_env("A=one # trailing\nB='literal #'\nC=plain\n") == {
        "A": "one",
        "B": "literal #",
        "C": "plain",
    }, "dotenv comment/single-quote parsing failed")

    path = root / "load.env"
    path.write_text('A="from-file"\nB="file-only"\n', encoding="utf-8")
    environ = {"A": "from-process"}
    loaded = load_env_file(path, environ)
    check(loaded == {"A": "from-file", "B": "file-only"}, "load_env_file return value")
    check(environ["A"] == "from-process", "process env must win over .env")
    check(environ["B"] == "file-only", ".env value should be loaded")
    ok("dotenv 解析/写入/环境变量优先级")


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #


def test_validation() -> None:
    check(core.normalize_endpoint("10.0.0.5") == "10.0.0.5:17890", "default endpoint port")
    check(core.normalize_endpoint("10.0.0.5:9000") == "10.0.0.5:9000", "explicit endpoint port")
    check(core.normalize_endpoint("[::1]:17890") == "[::1]:17890", "IPv6 endpoint")
    endpoints, error = core.split_endpoints("10.0.0.5, 10.0.0.6:9000")
    check(error is None and endpoints == ["10.0.0.5:17890", "10.0.0.6:9000"], "endpoint list")
    try:
        core.normalize_endpoint("::1")
    except ValueError:
        pass
    else:
        raise AssertionError("bare IPv6 endpoint should be rejected")
    check(core.parse_transports("tcp,udp") == ["tcp", "udp"], "transports")
    check(core.format_host_port("::1", 8818) == "[::1]:8818", "IPv6 host:port")
    check(core.validate_host("[::1]") is not None, "bracketed listen address should be rejected")
    check(
        core.parse_services("file,status", client.ALLOWED_SERVICES)
        == ["status", "file"],
        "services should be canonicalised",
    )
    ok("端点/端口/服务参数校验")


# --------------------------------------------------------------------------- #
# server
# --------------------------------------------------------------------------- #


def server_args(repo: Path, *extra: str) -> list[str]:
    return [
        "server",
        "--yes",
        "--no-color",
        "--repo",
        str(repo),
        "--skip-deps",
        "--skip-vendor",
        "--no-service",
        "--no-verify",
        *extra,
    ]


def test_server_dry_run(root: Path) -> None:
    repo = make_repo(root, "server-dry")
    code, output = run_cli(
        server_args(repo, "--dry-run", "--data-dir", str(repo / "data"), "--port", "18818")
    )
    check(code == 0, f"server dry-run exit {code}: {output[-800:]}")
    check(not (repo / ".env").exists(), "dry-run must not write .env")
    check(not (repo / "deploy").exists(), "dry-run must not create deploy/")
    ok("服务端 dry-run 不落盘")


def test_server_install_and_update(root: Path) -> None:
    repo = make_repo(root, "server-install")
    data = repo / "data"
    base = [
        "--data-dir",
        str(data),
        "--host",
        "127.0.0.1",
        "--port",
        "18818",
        "--lchp-port",
        "18890",
    ]
    code, output = run_cli(server_args(repo, *base))
    check(code == 0, f"server install exit {code}: {output[-800:]}")
    env_path = repo / ".env"
    check(env_path.exists(), "server install should write .env")
    env = read_env(env_path)
    check(env["LUNADASH_HOST"] == "127.0.0.1", "server host")
    check(env["LUNADASH_PORT"] == "18818", "server port")
    check(env["LUNADASH_HOME"] == str(data), "server data dir")
    check(env["LUNADASH_LCHP_PORT"] == "18890", "server LCHP port")
    check(len(env["LUNADASH_JWT_SECRET"]) >= 43, "JWT secret length")
    check("LUNADASH_MASTER_PASSWORD" not in env, "fresh install must not pin a master password")
    if os.name != "nt":
        check(stat.S_IMODE(env_path.stat().st_mode) == 0o600, ".env should be 0600")
        check((repo / "deploy" / "lunadash.service").exists(), "systemd unit missing")
    else:
        check((repo / "deploy" / "start-panel.bat").exists(), "Windows start script missing")
        check((repo / "deploy" / "nssm-install-panel.ps1").exists(), "NSSM installer missing")

    secret = env["LUNADASH_JWT_SECRET"]
    with env_path.open("a", encoding="utf-8") as handle:
        handle.write('LUNADASH_CUSTOM="keep-me"\n')
    code, output = run_cli(server_args(repo, "--data-dir", str(data), "--port", "18819"))
    check(code == 0, f"server update exit {code}: {output[-800:]}")
    updated = read_env(env_path)
    check(updated["LUNADASH_JWT_SECRET"] == secret, "update must preserve JWT secret")
    check(updated["LUNADASH_PORT"] == "18819", "update should apply new port")
    check(updated.get("LUNADASH_CUSTOM") == "keep-me", "unknown .env keys should be preserved")
    check((repo / "deploy" / "backups").is_dir(), "update should back up .env")

    code, output = run_cli(
        server_args(repo, "--data-dir", str(data), "--port", "18819", "--rotate-jwt")
    )
    check(code == 0, f"rotate-jwt exit {code}: {output[-800:]}")
    check(
        read_env(env_path)["LUNADASH_JWT_SECRET"] != secret,
        "--rotate-jwt should replace the secret",
    )
    ok("服务端安装/更新/JWT 保留与轮换")


def test_server_bad_env_recovery(root: Path) -> None:
    repo = make_repo(root, "server-bad-env")
    (repo / ".env").write_text("NOT A VALID LINE\n", encoding="utf-8")
    code, _ = run_cli(server_args(repo, "--data-dir", str(repo / "data")))
    check(code == 1, "malformed .env should fail without --reset-env")
    code, output = run_cli(
        server_args(repo, "--data-dir", str(repo / "data"), "--reset-env")
    )
    check(code == 0, f"--reset-env recovery failed: {output[-800:]}")
    check("LUNADASH_JWT_SECRET" in read_env(repo / ".env"), "recovered .env is invalid")
    ok("损坏 .env 的失败与 --reset-env 恢复")


# --------------------------------------------------------------------------- #
# client
# --------------------------------------------------------------------------- #


def client_args(repo: Path, config: Path, *extra: str) -> list[str]:
    return [
        "client",
        "--yes",
        "--no-color",
        "--repo",
        str(repo),
        "--config",
        str(config),
        "--skip-deps",
        "--no-service",
        "--no-verify",
        *extra,
    ]


def test_client_dry_run(root: Path) -> None:
    repo = make_repo(root, "client-dry")
    config = repo / "conf" / "lunaconn.yaml"
    code, output = run_cli(
        client_args(
            repo,
            config,
            "--dry-run",
            "--node-id",
            "11111111-1111-4111-8111-111111111111",
            "--dash-node-id",
            "22222222-2222-4222-8222-222222222222",
            "--dash-endpoint",
            "127.0.0.1:18890",
        )
    )
    check(code == 0, f"client dry-run exit {code}: {output[-800:]}")
    check(not config.exists(), "dry-run must not write agent config")
    check(not config.with_name("lunaconn.installer.json").exists(), "dry-run sidecar")
    ok("子机 dry-run 不落盘")


def test_client_install_and_update(root: Path) -> None:
    repo = make_repo(root, "client-install")
    config = repo / "conf" / "lunaconn.yaml"
    node_id = "11111111-1111-4111-8111-111111111111"
    dash_id = "22222222-2222-4222-8222-222222222222"
    psk = "0123456789abcdefghijklmnopqrstuvwxyzABCD"
    args = client_args(
        repo,
        config,
        "--node-id",
        node_id,
        "--node-name",
        "test-node",
        "--listen",
        "127.0.0.1",
        "--agent-port",
        "18891",
        "--dash-node-id",
        dash_id,
        "--dash-endpoint",
        "127.0.0.1:18890",
        "--psk",
        psk,
        "--services",
        "control,status",
        "--transports",
        "udp,tcp",
    )
    code, output = run_cli(args)
    check(code == 0, f"client install exit {code}: {output[-1200:]}")
    check(config.exists(), "agent config missing")
    sidecar_path = config.with_name("lunaconn.installer.json")
    check(sidecar_path.exists(), "installer sidecar missing")

    data = yaml.safe_load(config.read_text(encoding="utf-8"))
    check(data["node"]["id"] == node_id, "node id")
    check(data["node"]["listen"] == "127.0.0.1", "listen address")
    check(data["node"]["port"] == 18891, "listen port")
    check(data["dash"]["node_id"] == dash_id, "dash node id")
    check(data["dash"]["endpoints"] == ["127.0.0.1:18890"], "dash endpoints")
    check(data["dash"]["dial"] is True, "agent should dial by default")
    check(data["dash"]["psk"] == psk, "PSK")
    check(data["services"]["enabled"] == ["control", "status"], "services")
    if os.name != "nt":
        check(stat.S_IMODE(config.stat().st_mode) == 0o600, "agent config should be 0600")
        check((repo / "deploy" / "start-agent.sh").exists(), "agent start script missing")
    else:
        check((repo / "deploy" / "start-agent.bat").exists(), "agent start script missing")

    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    check(sidecar["node_id"] == node_id and sidecar["psk"] == psk, "sidecar identity")
    check(sidecar["direction"] == "agent", "direction should default to agent dial-out")

    # Update without repeating identity flags: sidecar must supply them.
    code, output = run_cli(
        client_args(repo, config, "--force", "--listen", "0.0.0.0")
    )
    check(code == 0, f"client update exit {code}: {output[-1200:]}")
    updated = yaml.safe_load(config.read_text(encoding="utf-8"))
    check(updated["node"]["id"] == node_id, "update must preserve node id")
    check(updated["dash"]["psk"] == psk, "update must preserve PSK")
    check(updated["dash"]["endpoints"] == ["127.0.0.1:18890"], "update must preserve endpoints")
    check(updated["node"]["listen"] == "0.0.0.0", "CLI --listen should override sidecar")
    check((repo / "deploy" / "backups").is_dir(), "update should back up config")

    # Direction and file service update.
    share = root / "share"
    share.mkdir()
    code, output = run_cli(
        client_args(
            repo,
            config,
            "--force",
            "--no-dial",
            "--services",
            "control,file",
            "--file-root",
            str(share),
            "--file-readonly",
        )
    )
    check(code == 0, f"client direction update exit {code}: {output[-1200:]}")
    changed = yaml.safe_load(config.read_text(encoding="utf-8"))
    check(changed["dash"]["dial"] is False, "--no-dial should disable dialing")
    check(changed["services"]["enabled"] == ["control", "file"], "file service")
    check(changed["services"]["file_roots"] == [str(share)], "file roots")
    check(changed["services"]["file_write"] is False, "--file-readonly")
    ok("子机安装/更新/方向/文件服务")

    # A conflicting config without --force must fail.
    code, _ = run_cli(
        client_args(
            repo,
            config,
            "--dash-node-id",
            dash_id,
            "--dash-endpoint",
            "127.0.0.1:18890",
        )
    )
    check(code == 1, "existing config without --force should fail in non-interactive mode")
    ok("子机非交互未加 --force 时拒绝覆盖")


def test_client_required_dash_id(root: Path) -> None:
    repo = make_repo(root, "client-required")
    config = repo / "lunaconn.yaml"
    code, output = run_cli(
        client_args(
            repo,
            config,
            "--node-id",
            "11111111-1111-4111-8111-111111111111",
            "--dash-endpoint",
            "127.0.0.1:18890",
        )
    )
    check(code == 1, "missing --dash-node-id should fail")
    check("非交互模式缺少必填参数" in output, "error should explain the missing argument")
    ok("子机非交互缺少面板 node_id 时报错")


def test_client_file_needs_root(root: Path) -> None:
    repo = make_repo(root, "client-file-only")
    config = repo / "lunaconn.yaml"
    code, output = run_cli(
        client_args(
            repo,
            config,
            "--node-id",
            "11111111-1111-4111-8111-111111111111",
            "--dash-node-id",
            "22222222-2222-4222-8222-222222222222",
            "--dash-endpoint",
            "127.0.0.1:18890",
            "--services",
            "file",
        )
    )
    check(code == 1, "file-only without roots should fail")
    check("file 服务" in output, "error should mention the file service")
    check(not config.exists(), "failed validation must not write the agent config")
    ok("仅启用 file 且无根目录时报错")


# --------------------------------------------------------------------------- #
# service assets / app config
# --------------------------------------------------------------------------- #


def test_service_rendering() -> None:
    unit = service_assets.render_systemd_unit(
        unit_name="lunadash.service",
        description="LunaDash server panel",
        exec_args=["/opt/lunadash/.venv/bin/python", "-m", "uvicorn", "app.main:app"],
        working_dir=Path("/opt/lunadash"),
        scope="system",
        user="lunadash",
    )
    check("User=lunadash" in unit, "system unit should set User")
    check("WantedBy=multi-user.target" in unit, "system unit target")
    check("ExecStart=" in unit and "uvicorn" in unit, "ExecStart")
    user_unit = service_assets.render_systemd_unit(
        unit_name="lunaconn-agent.service",
        description="LunaConn agent",
        exec_args=["/opt/lunadash/.venv/bin/python", "/opt/lunadash/agents/lunaconn_agent.py"],
        working_dir=Path("/opt/lunadash"),
        scope="user",
    )
    check("User=" not in user_unit, "user unit must not set User")
    check("WantedBy=default.target" in user_unit, "user unit target")
    bat = service_assets.render_bat_start(
        "LunaDash panel",
        Path(r"C:\lunadash"),
        [r"C:\lunadash\.venv\Scripts\python.exe", "-m", "uvicorn"],
        Path(r"C:\lunadash\data\logs\panel.log"),
    )
    check(">>" in bat and "\r\n" in bat, "Windows launcher redirection")
    vbs = service_assets.render_vbs(Path(r"C:\lunadash\deploy\start-panel.bat"))
    check("Chr(34)" in vbs and "WScript.Shell" in vbs, "hidden launcher")
    task = service_assets.render_task_install_ps1("LunaDashPanel", "run-hidden-panel.vbs")
    check("Register-ScheduledTask" in task and "AtLogOn" in task, "scheduled task")
    nssm = service_assets.render_nssm_install_ps1(
        "LunaDashPanel",
        Path(r"C:\Program Files\Python311\python.exe"),
        ["-m", "uvicorn", "app.main:app"],
        Path(r"C:\My Repo"),
        Path(r"C:\My Repo\data\logs\panel.log"),
    )
    check("& nssm install $service $python $argLine" in nssm, "NSSM install command")
    check("My Repo" in nssm and "AppDirectory" in nssm, "NSSM paths")
    ok("systemd / bat / vbs / 计划任务 / NSSM 模板")


def test_app_config_env(root: Path) -> None:
    env_file = root / "panel.env"
    data_dir = root / "panel-data"
    env_file.write_text(
        dump_env(
            {
                "LUNADASH_HOST": "0.0.0.0",
                "LUNADASH_PORT": "18881",
                "LUNADASH_HOME": str(data_dir),
                "LUNADASH_JWT_SECRET": "x" * 48,
            }
        ),
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment.update(
        {"LUNADASH_ENV_FILE": str(env_file), "PYTHONIOENCODING": "utf-8"}
    )
    environment.pop("LUNADASH_HOST", None)
    environment.pop("LUNADASH_PORT", None)
    environment.pop("LUNADASH_HOME", None)
    command = [
        sys.executable,
        "-c",
        (
            "from app.config import settings;"
            "print(settings.host, settings.port, settings.data_dir)"
        ),
    ]
    result = subprocess.run(
        command, cwd=str(ROOT), env=environment, capture_output=True, text=True, timeout=60
    )
    check(result.returncode == 0, f"app.config import failed: {result.stderr[-500:]}")
    check("0.0.0.0 18881" in result.stdout, f"unexpected settings: {result.stdout!r}")
    check(str(data_dir) in result.stdout, "data dir from .env not applied")
    ok("app/config.py 自动加载 .env")


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #


def main() -> int:
    if yaml is None:
        print("[x] 需要 PyYAML 运行测试：.venv\\Scripts\\python.exe scripts\\test_installer.py")
        return 1
    root = ROOT / f".tmp-installer-tests-{uuid.uuid4().hex[:8]}"
    root.mkdir()
    print(f"临时测试目录: {root}")
    try:
        test_envfile(root)
        test_validation()
        test_service_rendering()
        test_app_config_env(root)
        test_server_dry_run(root)
        test_server_install_and_update(root)
        test_server_bad_env_recovery(root)
        test_client_dry_run(root)
        test_client_install_and_update(root)
        test_client_required_dash_id(root)
        test_client_file_needs_root(root)
    except AssertionError as exc:
        print(f"[x] FAILED: {exc}")
        return 1
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"\n全部通过：{PASSED} 项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
