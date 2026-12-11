"""Command-line entry point for the LunaDash installer."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, client, core, server
from .errors import InstallError, UserAbort
from .ui import UI

ROLE_SERVER = "server"
ROLE_CLIENT = "client"


def main(argv: list[str] | None = None) -> int:
    if not sys.stdout.isatty():
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if sys.version_info < core.MIN_PYTHON:
        print(
            f"[x] 需要 Python {core.MIN_PYTHON[0]}.{core.MIN_PYTHON[1]} 或更高版本，"
            f"当前为 {sys.version.split()[0]}"
        )
        return 1
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        return _interactive_menu()

    if args_list[0] in ("-h", "--help", "help"):
        print(_top_help())
        return 0
    if args_list[0] in ("-V", "--version"):
        print(f"LunaDash installer {__version__}")
        return 0

    role = args_list.pop(0)
    if role not in (ROLE_SERVER, ROLE_CLIENT):
        print(f"[x] 未知安装角色：{role}\n")
        print(_top_help())
        return 2

    parser = build_parser(role)
    args = parser.parse_args(args_list)

    try:
        repo = core.resolve_repo(args.repo)
    except InstallError as exc:
        print(f"[x] {exc}")
        return 1

    log_path = None if args.dry_run else (args.log_file or repo / "install.log")
    ui = UI(
        assume_yes=args.yes,
        color=False if args.no_color else None,
        log_path=log_path,
        verbose=args.verbose,
    )
    try:
        return _dispatch(role, args, repo, ui)
    finally:
        ui.close()


def _dispatch(role: str, args: argparse.Namespace, repo: Path, ui: UI) -> int:
    try:
        if role == ROLE_SERVER:
            return server.run(ui, args, repo)
        return client.run(ui, args, repo)
    except UserAbort as exc:
        ui.warn(str(exc))
        return 130
    except InstallError as exc:
        ui.error(str(exc))
        return 1
    except OSError as exc:
        ui.error(f"文件操作失败：{exc}")
        return 1
    except KeyboardInterrupt:
        ui.warn("已取消")
        return 130


# --------------------------------------------------------------------------- #
# argument parsing
# --------------------------------------------------------------------------- #


def _common_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--repo", help="LunaDash 项目目录（默认：install.py 所在目录）")
    parser.add_argument("-y", "--yes", action="store_true", help="非交互模式：使用参数/默认值")
    parser.add_argument("--dry-run", action="store_true", help="只显示安装计划，不写任何文件")
    parser.add_argument("--no-color", action="store_true", help="禁用彩色输出")
    parser.add_argument("--verbose", action="store_true", help="输出详细信息与命令")
    parser.add_argument("--log-file", help="安装日志路径（默认 <repo>/install.log）")
    return parser


def build_parser(role: str) -> argparse.ArgumentParser:
    common = _common_parser()
    if role == ROLE_SERVER:
        parser = argparse.ArgumentParser(
            prog="python install.py server",
            description="安装/更新 LunaDash 服务端（面板）",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            parents=[common],
            epilog=(
                "示例:\n"
                "  python install.py server\n"
                "  python install.py server --yes --host 0.0.0.0 --port 8818\n"
                "  python install.py server --yes --data-dir D:\\lunadash-data --service\n"
            ),
        )
        parser.add_argument("--data-dir", help="数据目录（SQLite/凭据库/节点身份）")
        parser.add_argument("--host", help="面板监听地址（默认 127.0.0.1）")
        parser.add_argument("--port", type=int, help="面板端口（默认 8818）")
        parser.add_argument("--lchp-host", help="LCHP 监听地址（默认 0.0.0.0）")
        parser.add_argument("--lchp-port", type=int, help="LCHP 端口（默认 17890）")
        parser.add_argument("--lchp-retry", type=float, help="LCHP 重试间隔秒数（默认 10）")
        parser.add_argument("--venv", help="虚拟环境目录（默认 <repo>/.venv）")
        parser.add_argument("--skip-deps", action="store_true", help="不创建虚拟环境、不安装依赖")
        parser.add_argument("--skip-vendor", action="store_true", help="不下载前端静态资源")
        parser.add_argument("--index-url", help="PyPI 镜像地址")
        parser.add_argument(
            "--service",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="立即注册/启用开机自启（--no-service 只生成文件）",
        )
        parser.add_argument(
            "--service-scope",
            choices=("system", "user"),
            help="Linux systemd 安装范围",
        )
        parser.add_argument(
            "--verify",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="安装后执行启动自检",
        )
        parser.add_argument("--rotate-jwt", action="store_true", help="重新生成 JWT 密钥")
        parser.add_argument("--reset-env", action="store_true", help="无法解析 .env 时直接重建")
        parser.add_argument(
            "--auto-unlock",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="启用主密码自动解锁（需凭据库已存在）",
        )
        parser.add_argument(
            "--master-password",
            help="自动解锁主密码；建议改用 LUNADASH_INSTALL_MASTER_PASSWORD 避免进入 shell 历史",
        )
        return parser

    parser = argparse.ArgumentParser(
        prog="python install.py client",
        description="安装/更新 LunaConn 子机（agent）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
        epilog=(
            "示例:\n"
            "  python install.py client\n"
            "  python install.py client --yes --dash-node-id <uuid> \\\n"
            "      --dash-endpoint 10.0.0.5:17890\n"
            "  python install.py client --yes --force --config /etc/lunaconn.yaml\n"
        ),
    )
    parser.add_argument("--config", help="agent YAML 路径（默认 <repo>/lunaconn.yaml）")
    parser.add_argument("--node-id", help="子机 node_id（默认自动生成 UUID 或沿用旧值）")
    parser.add_argument("--node-name", help="面板显示的节点名称")
    parser.add_argument("--listen", help="LCHP 监听地址（默认 0.0.0.0）")
    parser.add_argument("--agent-port", type=int, help="LCHP 端口（默认 17890）")
    parser.add_argument("--dash-node-id", help="面板节点 ID（LunaConn 页顶部显示）")
    parser.add_argument(
        "--dash-endpoint",
        action="append",
        help="面板 LCHP 端点 host:port，可重复",
    )
    parser.add_argument("--psk", help="LCHP PSK（默认自动生成或沿用旧值）")
    parser.add_argument(
        "--dial",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="是否由子机主动拨号（--no-dial 表示仅等待面板拨入）",
    )
    parser.add_argument("--transports", help="传输优先级，例如 udp,tcp 或 tcp,udp")
    parser.add_argument("--services", help="启用的服务，例如 control,status,ssh,rdp,file")
    parser.add_argument("--ssh-port", type=int, help="本机 SSH 端口（默认 22）")
    parser.add_argument("--rdp-port", type=int, help="本机 RDP 端口（默认 3389）")
    parser.add_argument(
        "--file-root",
        action="append",
        help="文件服务根目录，可重复；留空表示禁用文件服务",
    )
    parser.add_argument("--file-readonly", action="store_true", help="文件服务只读")
    parser.add_argument("--force", action="store_true", help="覆盖已有配置（自动备份）")
    parser.add_argument("--venv", help="虚拟环境目录（默认 <repo>/.venv）")
    parser.add_argument("--skip-deps", action="store_true", help="不创建虚拟环境、不安装依赖")
    parser.add_argument("--index-url", help="PyPI 镜像地址")
    parser.add_argument(
        "--service",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="立即注册/启用开机自启（--no-service 只生成文件）",
    )
    parser.add_argument(
        "--service-scope",
        choices=("system", "user"),
        help="Linux systemd 安装范围",
    )
    parser.add_argument(
        "--verify",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="安装后启动 agent 自检",
    )
    return parser


# --------------------------------------------------------------------------- #
# interactive menu / help
# --------------------------------------------------------------------------- #


def _interactive_menu() -> int:
    if not sys.stdin.isatty():
        print("[x] 非交互环境请显式指定角色：python install.py server 或 client")
        print()
        print(_top_help())
        return 2
    try:
        repo = core.resolve_repo(None)
    except InstallError as exc:
        print(f"[x] {exc}")
        return 1
    ui = UI(log_path=repo / "install.log")
    try:
        ui.banner("LunaDash 安装程序", f"版本 {__version__} | 交互式菜单")
        choice = ui.choose(
            "请选择要执行的操作",
            [
                ("server", "服务端（面板）", "在控制机安装/更新 LunaDash 面板"),
                ("client", "子机（LunaConn agent）", "在目标服务器安装/更新 agent"),
                ("help", "查看帮助", "显示安装器用法与示例"),
                ("exit", "退出", ""),
            ],
            "server",
        )
        if choice == "exit":
            return 0
        if choice == "help":
            print()
            print(_top_help())
            return 0
        args = build_parser(choice).parse_args([])
        args.repo = str(repo)
        return _dispatch(choice, args, repo, ui)
    except UserAbort as exc:
        ui.warn(str(exc))
        return 130
    except InstallError as exc:
        ui.error(str(exc))
        return 1
    except KeyboardInterrupt:
        ui.warn("已取消")
        return 130
    finally:
        ui.close()


def _top_help() -> str:
    return (
        "LunaDash 命令行交互式安装程序\n"
        "\n"
        "用法:\n"
        "  python install.py                 交互式菜单\n"
        "  python install.py server [选项]   安装/更新服务端（面板）\n"
        "  python install.py client [选项]   安装/更新子机（LunaConn agent）\n"
        "\n"
        "常用选项:\n"
        "  -y, --yes        非交互模式，使用命令行参数和默认值\n"
        "      --dry-run    只显示安装计划，不写任何文件\n"
        "      --no-color   禁用彩色输出\n"
        "      --verbose    显示命令与详细输出\n"
        "      --repo PATH  指定 LunaDash 项目目录\n"
        "\n"
        "示例:\n"
        "  python install.py server --yes --host 0.0.0.0 --port 8818\n"
        "  python install.py server --yes --service\n"
        "  python install.py client --yes --dash-node-id <uuid> \\\n"
        "      --dash-endpoint 10.0.0.5:17890 --psk <psk>\n"
        "\n"
        "更多选项:\n"
        "  python install.py server --help\n"
        "  python install.py client --help\n"
        "\n"
        "设计/运维说明见 docs/installer.md。\n"
    )
