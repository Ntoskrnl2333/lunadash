"""lunadash configuration.

All runtime state (sqlite db, vault salt, logs) lives under a single data
directory. Default is <repo>/data but can be overridden with LUNADASH_HOME.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .envfile import load_env_file

REPO_ROOT = Path(__file__).resolve().parent.parent

# Optional .env file written by ``install.py``.  It is loaded with setdefault
# semantics, so variables exported by the process always win.  A malformed
# file must never prevent the panel from starting.
ENV_FILE = Path(os.environ.get("LUNADASH_ENV_FILE") or REPO_ROOT / ".env").expanduser()
if ENV_FILE.is_file():
    try:
        load_env_file(ENV_FILE)
    except (OSError, ValueError) as exc:
        print(f"[lunadash] ignoring env file {ENV_FILE}: {exc}", file=sys.stderr)


class Settings:
    def __init__(self) -> None:
        self.data_dir = Path(os.environ.get("LUNADASH_HOME", REPO_ROOT / "data")).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.static_dir = REPO_ROOT / "static"
        self.host = os.environ.get("LUNADASH_HOST", "127.0.0.1")
        self.port = int(os.environ.get("LUNADASH_PORT", "8818"))

        # Secrets / tuning (dev defaults; override in production via env).
        self.jwt_secret = os.environ.get(
            "LUNADASH_JWT_SECRET", "dev-only-insecure-secret-change-me"
        )
        self.jwt_access_ttl = int(os.environ.get("LUNADASH_JWT_TTL", str(12 * 3600)))
        self.master_password_env = os.environ.get("LUNADASH_MASTER_PASSWORD", "")
        # Mark the session cookie Secure when the panel is always served over HTTPS.
        self.cookie_secure = os.environ.get("LUNADASH_COOKIE_SECURE", "0") not in ("0", "false", "False")

        # Collector tuning
        self.metric_interval_s = float(os.environ.get("LUNADASH_METRIC_INTERVAL", "2"))
        self.ring_seconds = int(os.environ.get("LUNADASH_RING_SECONDS", "1800"))
        self.offline_after_s = float(os.environ.get("LUNADASH_OFFLINE_AFTER", "15"))

        # LunaConn hybrid protocol (LCHP)
        self.lchp_host = os.environ.get("LUNADASH_LCHP_HOST", "0.0.0.0")
        self.lchp_port = int(os.environ.get("LUNADASH_LCHP_PORT", "17890"))
        self.lchp_enabled = os.environ.get("LUNADASH_LCHP_ENABLED", "1") not in ("0", "false", "False")
        self.lchp_retry_interval = float(os.environ.get("LUNADASH_LCHP_RETRY", "10"))
        self.lchp_node_path = self.data_dir / "lunaconn-node.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "lunadash.db"

    @property
    def secret_path(self) -> Path:
        return self.data_dir / "vault.json"
settings = Settings()
