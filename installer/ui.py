"""Terminal UI helpers for the installer.

The installer has to run before the project's virtual environment exists, so
this module uses the standard library only.  Every line printed by the UI is
also appended to an optional log file, with secrets redacted by callers.
"""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .errors import InstallError, UserAbort


class UI:
    def __init__(
        self,
        *,
        assume_yes: bool = False,
        color: bool | None = None,
        log_path: str | os.PathLike[str] | None = None,
        verbose: bool = False,
    ) -> None:
        self.assume_yes = assume_yes
        self.verbose = verbose
        self.color = _supports_color() if color is None else color
        self.log_path: Path | None = None
        self._log = None
        if log_path is not None:
            try:
                target = Path(log_path)
                target.parent.mkdir(parents=True, exist_ok=True)
                self._log = target.open("a", encoding="utf-8")
                self.log_path = target
            except OSError as exc:
                print(f"[!] 无法写入安装日志 {log_path}: {exc}", file=sys.stderr)

    # -- low level --------------------------------------------------------

    def close(self) -> None:
        if self._log is not None:
            self._log.flush()
            self._log.close()
            self._log = None

    def _write(self, plain: str, color_code: str | None = None) -> None:
        if self._log is not None:
            self._log.write(plain + "\n")
            self._log.flush()
        if color_code and self.color:
            print(f"\x1b[{color_code}m{plain}\x1b[0m")
        else:
            print(plain)

    # -- blocks -----------------------------------------------------------

    def banner(self, title: str, subtitle: str = "") -> None:
        self._write("=" * 64)
        self._write(f" {title}", "1;36")
        if subtitle:
            self._write(f" {subtitle}", "2")
        self._write("=" * 64)

    def section(self, step: int, total: int, title: str) -> None:
        self._write("")
        self._write(f"[{step}/{total}] {title}", "1;36")
        self._write("-" * 56)

    # -- messages ---------------------------------------------------------

    def info(self, message: str) -> None:
        self._write(f"[*] {message}", "36")

    def ok(self, message: str) -> None:
        self._write(f"[OK] {message}", "32")

    def warn(self, message: str) -> None:
        self._write(f"[!] {message}", "33")

    def error(self, message: str) -> None:
        self._write(f"[x] {message}", "31")

    def detail(self, message: str) -> None:
        for line in str(message).splitlines() or [""]:
            self._write(f"    {line}", "2")

    def debug(self, message: str) -> None:
        if self.verbose:
            self._write(f"[debug] {message}", "2")

    def blank(self) -> None:
        self._write("")

    def kv(self, label: str, value: object, *, log_value: str | None = None) -> None:
        """Print a summary row; ``log_value`` redacts it in the log file."""
        text = str(value)
        plain = f"  {label}: {text}"
        if log_value is not None:
            logged = f"  {label}: {log_value}"
            if self._log is not None:
                self._log.write(logged + "\n")
                self._log.flush()
            if self.color:
                print(f"  {label}: \x1b[1m{text}\x1b[0m")
            else:
                print(plain)
            return
        if self.color:
            print(f"  {label}: \x1b[1m{text}\x1b[0m")
        else:
            print(plain)
        if self._log is not None:
            self._log.write(plain + "\n")
            self._log.flush()

    def summary(self, title: str, rows: Iterable[tuple[str, object]]) -> None:
        self.blank()
        self._write(title, "1")
        for label, value in rows:
            self.kv(label, value)

    # -- prompts ----------------------------------------------------------

    def _readline(self, prompt: str) -> str:
        try:
            return input(prompt)
        except EOFError as exc:
            raise UserAbort("输入已结束，安装未完成") from exc
        except KeyboardInterrupt as exc:
            raise UserAbort("已取消") from exc

    def ask(
        self,
        label: str,
        default: str | None = None,
        *,
        validator: Callable[[str], str | None] | None = None,
        allow_empty: bool = False,
        secret: bool = False,
    ) -> str:
        """Ask for a string; in non-interactive mode return ``default``."""
        if self.assume_yes:
            if default is None and not allow_empty:
                raise InstallError(f"非交互模式缺少必填参数：{label}")
            value = "" if default is None else str(default)
            if validator:
                problem = validator(value)
                if problem:
                    raise InstallError(f"{label}: {problem}")
            return value
        suffix = "" if secret else (f" [{default}]" if default is not None else "")
        while True:
            if secret:
                try:
                    raw = getpass.getpass(f"? {label}: ")
                except EOFError as exc:
                    raise UserAbort("输入已结束，安装未完成") from exc
            else:
                raw = self._readline(f"? {label}{suffix}: ")
            raw = raw.strip()
            if not raw:
                if default is not None:
                    value = str(default)
                elif allow_empty:
                    return ""
                else:
                    self.warn("此项不能为空")
                    continue
            else:
                value = raw
            if validator:
                problem = validator(value)
                if problem:
                    self.warn(problem)
                    continue
            return value

    def ask_int(
        self,
        label: str,
        default: int,
        *,
        minimum: int = 1,
        maximum: int = 65535,
    ) -> int:
        def validate(value: str) -> str | None:
            try:
                number = int(value)
            except ValueError:
                return "请输入整数"
            if not minimum <= number <= maximum:
                return f"请输入 {minimum}-{maximum} 之间的整数"
            return None

        return int(self.ask(label, str(default), validator=validate))

    def ask_secret(
        self,
        label: str,
        default: str | None = None,
        *,
        confirm: bool = False,
        min_len: int = 0,
        keep_existing: bool = False,
    ) -> str:
        if self.assume_yes:
            if default is None:
                raise InstallError(f"非交互模式缺少必填参数：{label}")
            if len(default) < min_len:
                raise InstallError(f"{label}: 长度至少 {min_len} 个字符")
            return default
        while True:
            hint = "（直接回车保留现有值）" if keep_existing and default is not None else ""
            try:
                value = getpass.getpass(f"? {label}{hint}: ")
            except EOFError as exc:
                raise UserAbort("输入已结束，安装未完成") from exc
            if not value and default is not None:
                return default
            if len(value) < min_len:
                self.warn(f"长度至少 {min_len} 个字符")
                continue
            if confirm:
                try:
                    again = getpass.getpass("? 再次输入以确认: ")
                except EOFError as exc:
                    raise UserAbort("输入已结束，安装未完成") from exc
                if again != value:
                    self.warn("两次输入不一致，请重试")
                    continue
            return value

    def confirm(self, label: str, default: bool = True) -> bool:
        if self.assume_yes:
            return default
        suffix = "[Y/n]" if default else "[y/N]"
        while True:
            raw = self._readline(f"? {label} {suffix}: ").strip().lower()
            if not raw:
                return default
            if raw in ("y", "yes", "是", "1", "true"):
                return True
            if raw in ("n", "no", "否", "0", "false"):
                return False
            self.warn("请输入 y 或 n")

    def choose(
        self,
        label: str,
        options: Sequence[tuple[str, str, str]],
        default: str,
    ) -> str:
        """Pick one option by key or number.

        ``options`` is a sequence of ``(key, title, description)`` tuples.
        """
        keys = [item[0] for item in options]
        if default not in keys:
            raise InstallError(f"内部错误：默认选项 {default!r} 不在候选项中")
        if self.assume_yes:
            return default
        self.blank()
        for index, (key, title, description) in enumerate(options, 1):
            marker = " (默认)" if key == default else ""
            self._write(f"  {index}) {title}{marker}", "1" if key == default else None)
            if description:
                self._write(f"     {description}", "2")
        while True:
            raw = self._readline(f"? {label} [{keys.index(default) + 1}]: ").strip()
            if not raw:
                return default
            if raw in keys:
                return raw
            if raw.isdigit() and 1 <= int(raw) <= len(options):
                return options[int(raw) - 1][0]
            self.warn(f"请输入 1-{len(options)} 或选项键名")

    def choose_many(
        self,
        label: str,
        options: Sequence[tuple[str, str, str]],
        default: Sequence[str],
    ) -> list[str]:
        keys = [item[0] for item in options]
        defaults = [key for key in keys if key in set(default)]
        if not defaults:
            defaults = list(keys)
        if self.assume_yes:
            return defaults
        self.blank()
        for index, (key, title, description) in enumerate(options, 1):
            mark = " (默认)" if key in defaults else ""
            self._write(f"  {index}) {title}{mark}{'：' + description if description else ''}",
                        "1" if key in defaults else None)
        prompt = f"? {label} [{'/'.join(defaults)}]: "
        while True:
            raw = self._readline(prompt).strip()
            if not raw:
                return defaults
            selected: list[str] = []
            for token in raw.replace("，", ",").split(","):
                token = token.strip()
                if not token:
                    continue
                if token in ("all", "*", "全部"):
                    selected = list(keys)
                    break
                if token.isdigit() and 1 <= int(token) <= len(options):
                    selected.append(options[int(token) - 1][0])
                elif token in keys:
                    selected.append(token)
                else:
                    selected = []
                    break
            if not selected:
                self.warn("请输入选项编号/名称，用逗号分隔；all 表示全部")
                continue
            return [key for key in keys if key in set(selected)]

    def ask_path(
        self,
        label: str,
        default: Path,
        *,
        base: Path,
        must_exist: bool = False,
    ) -> Path:
        raw = self.ask(label, str(default))
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = base / path
        path = path.resolve()
        if must_exist and not path.exists():
            raise InstallError(f"路径不存在：{path}")
        return path


def _supports_color() -> bool:
    stream = sys.stdout
    if not getattr(stream, "isatty", lambda: False)():
        return False
    if os.environ.get("NO_COLOR"):
        return False
    if os.name == "nt":
        return _enable_windows_ansi()
    return os.environ.get("TERM", "") != "dumb"


def _enable_windows_ansi() -> bool:
    """Enable virtual-terminal processing on modern Windows consoles."""
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:  # noqa: BLE001 - best effort only
        return False
