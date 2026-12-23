#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

PY_BIN="$(command -v python3 || command -v python)"
echo "[china-iptv-smart] 使用 Python: $PY_BIN"
exec "$PY_BIN" local_tune.py "$@"
