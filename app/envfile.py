"""Minimal ``.env`` file support shared by the panel and ``install.py``.

Only a small, predictable subset is supported:

* blank lines and lines starting with ``#`` are ignored
* an optional ``export `` prefix is accepted
* ``KEY=value``; a duplicate key keeps the last value
* double-quoted values understand ``\\\\``, ``\\"``, ``\\n``, ``\\r`` and
  ``\\t`` escapes, single-quoted values are literal, and unquoted values
  treat `` #`` (whitespace + hash) as the start of a trailing comment
* real process environment variables always win over file values

The installer writes every value double-quoted through :func:`dump_env`, so
round-tripping is guaranteed.  This module intentionally depends on the
standard library only: it is imported before the panel's dependencies exist.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Mapping, MutableMapping

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DQ_ESCAPES = {"\\": "\\", '"': '"', "n": "\n", "r": "\r", "t": "\t"}


def _parse_value(raw: str, lineno: int) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if raw[0] == '"':
        out: list[str] = []
        index = 1
        while index < len(raw):
            char = raw[index]
            if char == "\\" and index + 1 < len(raw):
                nxt = raw[index + 1]
                out.append(_DQ_ESCAPES.get(nxt, "\\" + nxt))
                index += 2
                continue
            if char == '"':
                return "".join(out)
            out.append(char)
            index += 1
        raise ValueError(f"line {lineno}: unterminated double quote")
    if raw[0] == "'":
        end = raw.find("'", 1)
        if end < 0:
            raise ValueError(f"line {lineno}: unterminated single quote")
        return raw[1:end]
    for marker in (" #", "\t#"):
        cut = raw.find(marker)
        if cut >= 0:
            raw = raw[:cut]
    return raw.strip()


def parse_env(text: str) -> dict[str, str]:
    """Parse dotenv-style ``text`` into a plain dictionary.

    Raises :class:`ValueError` with a line number for malformed input.
    """
    values: dict[str, str] = {}
    for lineno, original in enumerate(text.splitlines(), 1):
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, sep, value = line.partition("=")
        if not sep:
            raise ValueError(f"line {lineno}: expected KEY=VALUE")
        key = key.strip()
        if not _KEY_RE.fullmatch(key):
            raise ValueError(f"line {lineno}: invalid variable name {key!r}")
        values[key] = _parse_value(value, lineno)
    return values


def load_env_file(
    path: str | os.PathLike[str],
    environ: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    """Load ``path`` into ``environ`` without overwriting existing values.

    Missing files are ignored.  The parsed values are returned so callers can
    show what the file contributes.
    """
    target = Path(path)
    if not target.is_file():
        return {}
    values = parse_env(target.read_text(encoding="utf-8-sig"))
    env = os.environ if environ is None else environ
    for key, value in values.items():
        env.setdefault(key, value)
    return values


def dump_env(values: Mapping[str, str], header: str | None = None) -> str:
    """Render ``values`` as a dotenv document that :func:`parse_env` reads back."""
    lines: list[str] = []
    if header:
        lines.extend("# " + line for line in header.splitlines())
        if values:
            lines.append("")
    for key, value in values.items():
        if not _KEY_RE.fullmatch(key):
            raise ValueError(f"invalid variable name {key!r}")
        escaped = (
            str(value)
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
        )
        lines.append(f'{key}="{escaped}"')
    return "\n".join(lines) + "\n"
