#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_PY="$SCRIPT_DIR/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
    echo "[INFO] .venv not found, running setup_rpi_env.sh..."
    bash "$SCRIPT_DIR/setup_rpi_env.sh"
fi

# Default to primary RPi screen when launched from SSH if DISPLAY is unset
if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
    export DISPLAY=:0
fi

exec "$VENV_PY" -u "$SCRIPT_DIR/rpi_dispenser_ui.py" --fullscreen "$@"
