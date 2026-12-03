# Kamoer Stepper Motor RS485 (Modbus-RTU) Controller

Python GUI, driver, and CLI to control a Kamoer stepper motor / peristaltic pump over a **USB-to-RS485** adapter using **Modbus-RTU** (`pyserial` + `tkinter`).

## Setup & Launch (Conda GUI — Recommended)

### Option 1: 1-Click Launcher (auto-creates `kamoer_stepper` Conda environment)
- Double-click **`run_gui.bat`** (Command Prompt) or run **`.\run_gui.ps1`** (PowerShell).

### Option 2: Manual Conda Setup
```powershell
conda env create -f environment.yml
conda activate kamoer_stepper
python gui_app.py
```

### Option 3: Existing Python Environment (CLI or GUI)
```powershell
pip install -r requirements.txt
python gui_app.py
```

## Wiring (USB-RS485 to Kamoer Board)

- **USB-RS485 `A+` / `D+`** $\rightarrow$ Kamoer `RS485 A` (`485+`)
- **USB-RS485 `B-` / `D-`** $\rightarrow$ Kamoer `RS485 B` (`485-`)
- **GND** (if isolated / 3-wire RS485) $\rightarrow$ Kamoer `GND`
- Default serial parameters: **9600 baud, 8N1**

## GUI Features ([gui_app.py](gui_app.py))

- **USB-RS485 Port Selector & Auto-Detect**: Highlights USB-RS485 adapters and connects at configurable baud/parity.
- **Bus Scanner**: Probes `1` and `192 (0xC0)` quickly or scans `1..247`; double-click a discovered slave ID to select it.
- **Change Slave ID Shortcut (`Change ID...` / `Ctrl+I`)**: Quickly switch the target Slave ID in the UI or reprogram a motor's Modbus slave ID register (with a `Read Reg` check before writing).
- **Motor Control**: Continuous Start/Stop, Timed Run, Move Revolutions, RPM presets (`10/30/60/120`), CW/CCW direction, 4460.5 microstep subdivision, `0x1004` remote enable, Flash Save, and Emergency Stop.
- **Telemetry**: Read once or auto-poll every 1s (Running state, Direction, Actual RPM, Error Code, FW/HW version).
- **Raw Modbus Console & Hex Log**: Send arbitrary FC `0x01`/`0x03`/`0x04`/`0x05`/`0x06`/`0x10` frames with live color-coded TX/RX hex logging.

## Quick Start (CLI)

1. **List available COM ports**:
   ```powershell
   python drive_stepper.py ports
   ```

2. **Scan for your Kamoer device's Modbus slave ID**:
   ```powershell
   python drive_stepper.py --port COM4 scan --common --debug
   ```

3. **Run the stepper motor**:
   ```powershell
   # Default kamoer_step profile (matches old/main_machine.py: angle=180, subdiv=32, speed=20)
   python drive_stepper.py --port COM4 --profile kamoer_step --id 1 run --rpm 20 --step-angle 180 --subdivision 32 --dir cw --duration 5

   # M3-STP / BT-series profile (default slave ID = 1)
   python drive_stepper.py --port COM4 --profile m3_stp --id 1 run --rpm 60 --dir cw --duration 5

   # Kamoer 4460.5 driver board profile
   python drive_stepper.py --port COM4 --profile 4460_5 --id 1 run --rpm 60 --dir cw --duration 5

   # KCM / UIP / DIP profile (default slave ID = 0xC0 = 192; auto-enables coil 0x1004)
   python drive_stepper.py --port COM4 --profile kcm_uip --id 0xC0 run --rpm 30 --dir ccw --duration 5
   ```

4. **Change a motor's Modbus slave ID**:
   ```powershell
   python drive_stepper.py --port COM4 --profile 4460_5 --id 1 set-id --new-id 2 --save
   ```

5. **Send raw Modbus frames**:
   ```powershell
   # Enable RS485 remote mode (FC 0x05, coil 0x1004 = ON) on slave 0xC0
   python drive_stepper.py --port COM4 --id 0xC0 --debug raw --fc 0x05 --addr 0x1004 --values 1

   # Read 4 holding registers starting at 0x4001
   python drive_stepper.py --port COM4 --id 1 --debug raw --fc 0x03 --addr 0x4001 --count 4
   ```

## Python API Example

```python
from modbus_rtu import ModbusRTUClient
from kamoer_stepper import KamoerStepper

with ModbusRTUClient(port="COM4", baudrate=9600) as client:
    motor = KamoerStepper(client, slave_id=1, profile="m3_stp")
    motor.run_for(rpm=60.0, duration_s=3.0, cw=True)
```

If your specific Kamoer firmware uses different register addresses, instantiate `KamoerProfile(...)` with your exact coil/register offsets and pass it to `KamoerStepper(..., profile=custom_profile)`.
