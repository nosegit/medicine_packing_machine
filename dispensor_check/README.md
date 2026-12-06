# ESP32 RS-485 Daisy-Chain Verification & QA Suite (V7.5)

Complete diagnostic and verification software for daisy-chained ESP32-C3 dispenser boards running `dispenserUnit_V7_5.ino` over an RS-485 to Serial bus at **9600 baud**.

---

## 🚀 How to Run

Double-click **[run_gui.bat](run_gui.bat)** (or run `./run_gui.ps1`) or run in terminal:
```powershell
conda activate dispenser_check
python src/gui_app.py
```

---

## 🛠 Test Workflows Included

### 1. 📡 Board Ping Scan
- **Command**: `PING_<id>`
- **Response**: `ONLINE_<id>_VER_<version>` (e.g. `ONLINE_1_VER_V7.5`)
- Sequential 1-by-1 pinging across the daisy chain.
- Shows latency, firmware version, retry count, and Pass/Fail status.

### 2. 💡 LED Color Visual Self-Check
- **Commands**:
  - `SET_LED_<id>_<color>` (colors: `RED`, `GREEN`, `BLUE`, `YELLOW`, `ORANGE`, `PURPLE`, `WHITE`, `OFF`)
  - `SET_LED_<id>_NORMAL` (releases override and resumes status LED)
- **Features**:
  - One-click buttons to set all boards to any color.
  - **Auto-Cycle Mode**: Automatically cycles all boards through each color with a configurable pause (e.g. 1.5s).
  - **Inspection Checklist Table**: Record bus ACK replies and visual inspection results.
  - Quick action buttons: **Mark All PASS**, **Mark Selected FAIL**, **Mark Selected PASS**.
  - Double-click any row to toggle its Pass / Fail status.

### 3. 💊 Dispenser Motor & Pill Test
- **Commands**:
  - Trigger: `DISPENSE_<id>_<qty>` $\rightarrow$ `ACK_DISPENSE_<id>_<qty>`
  - Polling: `STATUS_D<id>` $\rightarrow$ `STATUS_D<id>_BUSY_<n>/<qty>` $\rightarrow$ `STATUS_D<id>_DONE_<qty>`
  - Stop/Reset: `RESET_D<id>` $\rightarrow$ `RESET_DONE_...`
- **Flowchart Modes**:
  - **Sequence Test (`▶ Start Sequence Test`)**:
    1. Triggers board 1 with set number of pills (default 5).
    2. Polls `STATUS_D1` with a **1-second delay** between checks.
    3. When status is `DONE`, marks `✔ PASS` and automatically moves to the next board.
    4. While checking, **"⏭ Skip Current Board"** stops checking, sends `RESET_D` to stop the motor, marks `✘ SKIPPED`, and advances to the next board.
  - **1-Board Test (`▶ Start 1-Board Test`)**:
    1. Triggers board *n* (set via spinbox or selected in table).
    2. Polls `STATUS_D<n>` with a **1-second delay**.
    3. When status is `DONE`, marks `✔ PASS` and finishes.
    4. While checking, **"⏭ Skip Current Board"** stops checking, stops motor via `RESET_D`, marks `✘ SKIPPED`, and ends the test.
- **Controls**:
  - `Pills to Dispense`: Configurable pill count (default: 5).
  - `Target Board (Single)`: Spinbox automatically syncs with selected table row.
  - `⏹ Stop Test`: Immediately stops test and shuts off active motor.
  - `⏹ Emergency Stop All (RESET_D)`: Immediately stops motors on all boards.

---

## 📂 Project Structure

- [run_gui.bat](run_gui.bat) / [run_gui.ps1](run_gui.ps1) - 1-click GUI launchers
- [run_web.bat](run_web.bat) / [run_web.ps1](run_web.ps1) - 1-click Mobile Web Control server launchers
- [requirements.txt](requirements.txt) / [environment.yml](environment.yml) - Python & Conda dependencies
- `src/`
  - [src/gui_app.py](src/gui_app.py) - Full multi-tab GUI testing station
  - [src/web_server.py](src/web_server.py) - Mobile web server for RS-485 Ping & Relay Power control
  - [src/relay_controller.py](src/relay_controller.py) - USB-Serial controller for Arduino Uno/Nano relay (pin A5)
  - [src/unit_test_tab.py](src/unit_test_tab.py) - Unit Test QC tab (USB flash + full board check)
  - [src/dispenser_protocol.py](src/dispenser_protocol.py) - Half-duplex RS-485 controller & protocol parser
  - [src/firmware_flasher.py](src/firmware_flasher.py) - ESP32-C3 binary ID patcher & `esptool` USB flasher
  - [src/cli_ping.py](src/cli_ping.py) - Headless CLI ping tool
- `tests/`
  - [tests/test_protocol.py](tests/test_protocol.py) - Unit tests (`python -m unittest discover -s tests`)
  - [tests/test_web_interface.py](tests/test_web_interface.py) - Relay controller & mobile web server tests
- `firmware/`
  - [firmware/dispenserUnit_V7_5.ino](firmware/dispenserUnit_V7_5.ino) - ESP32 firmware source
  - [firmware/arduino_relay_power/arduino_relay_power.ino](firmware/arduino_relay_power/arduino_relay_power.ino) - Arduino Uno/Nano relay power firmware (Pin A5, Active-LOW)
  - `firmware/binFile/` - Compiled ESP32-C3 binary artifacts
- `docs/`
  - [docs/communication.txt](docs/communication.txt) - RS-485 protocol notes

---

## 📱 Mobile Web Control (Ping + Relay Power on Pin A5)

1. Upload [firmware/arduino_relay_power/arduino_relay_power.ino](firmware/arduino_relay_power/arduino_relay_power.ino) to your Arduino Uno / Nano (`115200` baud, Relay `IN` wired to pin `A5`, Active-LOW: `LOW` = ON, `HIGH` = OFF).
2. Plug both the **USB-RS485 adapter** and **Arduino Uno/Nano** into the PC.
3. Run **[run_web.bat](run_web.bat)** (or `./run_web.ps1`, or `python src/web_server.py --rs485-port COM3 --relay-port COM4`).
   - For offline testing without hardware: `python src/web_server.py --demo`
4. Open the fixed mDNS URL **`http://dispenser.local:8080`** (or the printed **Mobile URL** `http://<PC-IP>:8080`) on your phone's web browser (same Wi-Fi network), select the two COM ports under **USB Port Connections** if not passed on startup, then toggle power and ping boards.
   - To customize the `.local` hostname: `--mdns-name mybox` (serves `http://mybox.local:8080`), or disable with `--no-mdns`.
