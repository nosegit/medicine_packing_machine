#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="${VENV_DIR:-$SCRIPT_DIR/.venv}"

if [ ! -x "$VENV_DIR/bin/python" ] || ! "$VENV_DIR/bin/python" -c "import serial, zeroconf" >/dev/null 2>&1; then
    echo "[INFO] .venv not ready, running setup_venv.sh first..."
    bash "$SCRIPT_DIR/setup_venv.sh"
fi

export PYTHONUNBUFFERED=1
echo "[INFO] Starting Dispenser Mobile Web Server via $VENV_DIR/bin/python ..."
exec "$VENV_DIR/bin/python" -u "$SCRIPT_DIR/web_server.py" "$@"
