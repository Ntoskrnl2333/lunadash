#!/usr/bin/env bash
# LunaDash interactive installer wrapper.
set -euo pipefail
cd "$(dirname "$0")"
exec "${PYTHON:-python3}" install.py "$@"
