#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="${VENV_DIR:-$SCRIPT_DIR/.venv}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "[ERROR] python3 not found. Install it with: sudo apt update && sudo apt install -y python3 python3-venv python3-pip"
    exit 1
fi

create_venv() {
    echo "[INFO] Creating Python virtual environment at $VENV_DIR ..."
    if ! "$PYTHON_BIN" -m venv "$VENV_DIR"; then
        rm -rf "$VENV_DIR"
        echo "[ERROR] Failed to create venv. On Debian/Ubuntu/Armbian, install:"
        echo "        sudo apt update && sudo apt install -y python3-venv python3-pip"
        exit 1
    fi
}

if [ ! -x "$VENV_DIR/bin/python" ]; then
    create_venv
fi

if ! "$VENV_DIR/bin/python" -m pip --version >/dev/null 2>&1; then
    echo "[WARN] pip not found in $VENV_DIR; attempting ensurepip..."
    if ! "$VENV_DIR/bin/python" -m ensurepip --upgrade >/dev/null 2>&1; then
        echo "[WARN] Recreating incomplete virtual environment at $VENV_DIR ..."
        rm -rf "$VENV_DIR"
        create_venv
    fi
fi

if ! "$VENV_DIR/bin/python" -m pip --version >/dev/null 2>&1; then
    echo "[ERROR] pip is still unavailable in $VENV_DIR. On Debian/Ubuntu/Armbian, install:"
    echo "        sudo apt update && sudo apt install -y python3-venv python3-pip"
    exit 1
fi

echo "[INFO] Installing dependencies from requirements.txt ..."
"$VENV_DIR/bin/python" -m pip install --upgrade pip >/dev/null 2>&1 || true
"$VENV_DIR/bin/python" -m pip install -r "$SCRIPT_DIR/requirements.txt"

echo "[OK] Virtual environment ready: $VENV_DIR"
echo "     Run the server with: ./run_web.sh"
