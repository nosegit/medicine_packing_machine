# RPi Dispenser Touchscreen UI

Self-contained folder ready to copy/push directly to a Raspberry Pi.

## Deploy & Run on Raspberry Pi

Copy this entire `rpi_dispenser` folder to your Raspberry Pi, then run:

```bash
cd rpi_dispenser
chmod +x setup_rpi_env.sh run_rpi_ui.sh
./setup_rpi_env.sh
./run_rpi_ui.sh
```

Running `./setup_rpi_env.sh` also creates a **Pill Dispenser UI** desktop icon (`~/Desktop/PillDispenserUI.desktop`) so you can launch it directly from the Raspberry Pi Desktop without opening a terminal.

## Defaults (matching `old/main_machine.py`)

- **Motor Port**: `/dev/ttyUSB0` (9600 baud, Modbus ID `1`)
- **Sensor Pin**: `GPIO 17` (Physical Pin 11, `pull_up=True`, `bounce_time=0.02`s / `20 ms`)
- **Stepper**: `step_angle=180`, `subdivision=32`, `speed=20`

## Features

- **CONTROL** page: Pill Count readout, Reset Count, manual Start/Stop, Speed change, quick target shortcuts (**10 PILLS**, **20 PILLS**, **30 PILLS**, or `F1`/`F2`/`F3`), and **DISPENSE N PILLS** start button.
- **PIN & DEBOUNCE** page: Sensor GPIO pin selector, Pull-Up toggle, and Debounce controls (`ms`/`s`, presets `Off`..`100ms`).
- **MOTOR SETTINGS** page: Serial port scan, Baud, Motor ID, Step Angle, Subdivision, Default Speed, Wait Reply, and Simulation Mode.
- **LOG** page: Live hardware and event log.

## Test Locally on Windows (Simulation Mode)

```powershell
.\run_rpi_ui.ps1 --sim
```
