#!/usr/bin/env bash
# lunadash - Linux/macOS launcher
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"

if [ ! -x ".venv/bin/python" ]; then
    echo "[lunadash] creating virtualenv ..."
    "$PY" -m venv .venv
    echo "[lunadash] installing requirements ..."
    .venv/bin/python -m pip install -r requirements.txt --quiet
fi

echo "[lunadash] downloading frontend vendor assets ..."
.venv/bin/python scripts/download_vendor.py || true

echo "[lunadash] starting on http://127.0.0.1:8818"
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8818
