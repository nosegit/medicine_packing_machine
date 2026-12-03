#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="$SCRIPT_DIR/.venv"

echo "[INFO] Checking python3 and tkinter..."
if ! python3 -c "import tkinter" >/dev/null 2>&1; then
    echo "[WARN] tkinter not found. Installing python3-tk via apt..."
    sudo apt-get update
    sudo apt-get install -y python3-tk python3-venv python3-lgpio
fi

if [ ! -d "$VENV_DIR" ]; then
    echo "[INFO] Creating Python virtual environment at $VENV_DIR..."
    python3 -m venv --system-site-packages "$VENV_DIR"
fi

echo "[INFO] Upgrading pip and installing RPi dispenser libraries..."
"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/pip" install -r "$SCRIPT_DIR/requirements.txt"

chmod +x "$SCRIPT_DIR/run_rpi_ui.sh" "$SCRIPT_DIR/setup_rpi_env.sh"

DESKTOP_DIR="${XDG_DESKTOP_DIR:-$HOME/Desktop}"
if [ -d "$DESKTOP_DIR" ]; then
    DESKTOP_FILE="$DESKTOP_DIR/PillDispenserUI.desktop"
    cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Pill Dispenser UI
Comment=Launch Medicine Pill Dispenser Touchscreen UI
Exec=$SCRIPT_DIR/run_rpi_ui.sh
Path=$SCRIPT_DIR
Icon=utilities-terminal
Terminal=false
Categories=Utility;
EOF
    chmod +x "$DESKTOP_FILE"
    echo "[OK] Desktop shortcut created: $DESKTOP_FILE"
fi

echo "[OK] Python environment ready: $VENV_DIR"
echo "Run UI with: ./run_rpi_ui.sh (or double-tap 'Pill Dispenser UI' on Desktop)"
