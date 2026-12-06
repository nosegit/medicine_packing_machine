# Dispenser Mobile Web Server (Orange Pi Zero 2)

Self-contained deployment folder for running the Dispenser Power & Ping web server on an **Orange Pi Zero 2** (Armbian / Debian / Ubuntu) using a standard Python virtual environment (`venv`) — no Conda required.

## Contents

- `web_server.py` — HTTP server & mobile web UI
- `mdns_service.py` — mDNS (`.local`) advertiser (`dispenser.local`)
- `dispenser_protocol.py` — RS-485 bus controller & `DEMO_SIMULATOR`
- `relay_controller.py` — Arduino Uno/Nano Pin A5 relay controller
- `requirements.txt` — Python dependencies (`pyserial>=3.5`, `zeroconf>=0.131.0`)
- `setup_venv.sh` — Creates `.venv/` and installs dependencies
- `run_web.sh` — Auto-sets up `.venv/` if missing and launches `web_server.py`

## 1. Copy Folder to Orange Pi Zero 2

From your Windows PC (PowerShell / terminal):

```powershell
scp -r orangepi_web_server orangepi@<ORANGEPI_IP>:~/
```

## 2. First-Time Board Prep (on Orange Pi)

Make sure Python 3 `venv` support is installed and your user can access USB serial devices (`/dev/ttyUSB*`, `/dev/ttyACM*`):

```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip
sudo usermod -aG dialout "$USER"
```

> Log out and back in (or reboot) once after adding yourself to the `dialout` group so serial port permissions apply.

## 3. Launch via Python `venv`

```bash
cd ~/orangepi_web_server
chmod +x setup_venv.sh run_web.sh
./run_web.sh
```

`./run_web.sh` creates `.venv/`, installs `pyserial`, and starts the server on port `8080`.

### Common Launch Options

- **Pre-select Linux serial ports on startup:**
  ```bash
  ./run_web.sh --rs485-port /dev/ttyUSB0 --relay-port /dev/ttyACM0
  ```
- **Offline test mode (no hardware attached):**
  ```bash
  ./run_web.sh --demo
  ```
- **Custom mDNS `.local` hostname (default `dispenser` -> `http://dispenser.local:8080`):**
  ```bash
  ./run_web.sh --mdns-name mybox
  ```
  (Use `--no-mdns` to disable mDNS advertising.)
- **Custom HTTP port:**
  ```bash
  ./run_web.sh --http-port 8080
  ```
- **Run manually with activated venv:**
  ```bash
  ./setup_venv.sh
  source .venv/bin/activate
  python -u web_server.py
  ```

Open `http://dispenser.local:8080` (or `http://<ORANGEPI_IP>:8080`) in your phone or PC browser on the same network.
