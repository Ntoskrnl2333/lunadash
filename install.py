#!/usr/bin/env python3
"""LunaDash interactive installer.

Examples:
    python install.py
    python install.py server
    python install.py client --yes --dash-node-id <uuid> --dash-endpoint 10.0.0.5:17890
"""

from __future__ import annotations

import sys
from pathlib import Path

# When stdout is redirected (CI, PowerShell pipelines, log capture), use UTF-8
# instead of the legacy Windows locale code page so Chinese output survives.
if not sys.stdout.isatty():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from installer.cli import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
