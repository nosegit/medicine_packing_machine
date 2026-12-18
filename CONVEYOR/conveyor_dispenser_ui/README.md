# Conveyor + Dispenser Control UI (`conveyor_dispenser_ui`)

PC control application for the Medicine Packing Machine.

It connects to:
- **Arduino Mega 2560** over USB Serial (**115200 baud**) running the
  essential firmware source:
  [`../FIRMWARE/src/unit_test/station_test_4_conveyor_dispenser.cpp`](../FIRMWARE/src/unit_test/station_test_4_conveyor_dispenser.cpp)
  (repo path: `CONVEYOR/FIRMWARE/src/unit_test/station_test_4_conveyor_dispenser.cpp`).
  It controls the conveyor (Cytron MDD20A), home sensor, station sensors and
  servos, and defines the serial protocol used by this UI.
- **ESP32-C3 dispenser boards** over USB-RS485 (**9600 baud**) using the
  protocol from `dispensor_check` (`PING_`, `DISPENSE_`, `STATUS_D`, `RESET_D`).

## Essential firmware

The UI and firmware are a matched pair. Keep the firmware in
`CONVEYOR/FIRMWARE` as the single source of truth — do not hand-maintain a
copied `.ino` file in this folder, because it will drift when the firmware or
serial protocol changes.

Firmware build inputs (PlatformIO project in `CONVEYOR/FIRMWARE`):

| File | Purpose |
| --- | --- |
| `src/unit_test/station_test_4_conveyor_dispenser.cpp` | Main firmware (the essential file) |
| `platformio.ini` | `[env:station_test_4_conveyor_dispenser]` build/upload config |
| `include/MDD20ADriver.h`, `src/MDD20ADriver.cpp` | Cytron MDD20A conveyor motor driver |
| `include/E18Sensor.h`, `src/E18Sensor.cpp` | Station/home photoelectric sensors |
| `include/Blinker.h` | Heartbeat LED helper |
| `arduino-libraries/Servo` | Servo library (installed automatically by PlatformIO) |

Build and upload from `CONVEYOR/FIRMWARE`:

```powershell
pio run -e station_test_4_conveyor_dispenser
pio run -e station_test_4_conveyor_dispenser -t upload
```

Every build regenerates the deployable binary in
`.pio/build/station_test_4_conveyor_dispenser/` (`firmware.hex` for AVR/Arduino
flashing, plus `firmware.elf`).

To build and copy the HEX to a stable release path in one step, run
`CONVEYOR/FIRMWARE/export_firmware.bat`:

```powershell
cd ..\FIRMWARE
.\export_firmware.bat
```

Output: `CONVEYOR/FIRMWARE/firmware_release/station_test_4_conveyor_dispenser.hex`.
The script builds the `station_test_4_conveyor_dispenser` environment, finds
`pio` on `PATH` or in `%USERPROFILE%\.platformio\penv\Scripts\pio.exe`, and
copies the freshly built HEX. `.pio/` is gitignored; `firmware_release/` is the
stable copied artifact.

**About `.ino` and `bin`:**

- PlatformIO does **not** automatically convert this project to a single
  `.ino`. There is no official PlatformIO-to-`.ino` converter; Arduino IDE
  expects an `.ino` sketch plus its local headers/sources (and the Servo
  library), so a copied sketch would need manual synchronization.
- Recommended workflow: keep the PlatformIO source as-is, use `pio run` or
  `export_firmware.bat` for builds, and use
  `firmware_release/station_test_4_conveyor_dispenser.hex` when a compiled
  image is needed. The export script regenerates it from the current source on
  every run, so it cannot silently go out of date.
- If Arduino IDE is required, generate the sketch from PlatformIO sources with
  a script (copy the `.cpp` into an `.ino` + copy the dependent
  headers/sources) instead of maintaining a second manual copy.

## Run

Double-click **`run.bat`**.

The launcher:
1. Uses an existing Conda env / creates the `conveyor_dispenser_ui` Conda
   environment from `environment.yml`.
2. Falls back to system Python if Conda is not installed.
3. Installs `requirements.txt` packages if missing.
4. Launches `src/gui_app.py`.

Manual launch:
```powershell
conda activate conveyor_dispenser_ui
python src/gui_app.py
```

## Upload firmware to Arduino Mega

```powershell
cd ..\FIRMWARE
pio run -e station_test_4_conveyor_dispenser -t upload
```

Pin map (from `CONVEYOR/FIRMWARE/README.md`):
- Conveyor motor M1: PWM `D8`, DIR `D22`
- Station sensors: Photo 1-4 = `D38`, `D39`, `D40`, `D41`
- Home sensor: Photo 5 = `D42`
- Servos: `D48`-`D51` (idle `0°`, toggle `90°`)
- Buttons: MOVE `D53`, STOP `D52`

## How to use

1. **Connect** the Conveyor (Arduino Mega) COM port and the Dispenser RS-485
   COM port. `DEMO_SIMULATOR` is available in both dropdowns for offline tests.
2. **Ping all boards** on the dispenser bus. Only boards that respond turn
   green and become clickable; offline boards stay disabled.
3. **Select which pill/dispenser to dispense** by clicking green board buttons to
   add them to the sequence. Set the default quantity before clicking; edit
   per-row quantity in the queue. Click a queued (dark green ✓) board again to
   remove it from the queue.
4. **Select final destination and mode**:
   - **Full loop** — move N carriers (`16` = one full loop, adjustable).
   - **Smart station** — move directly to the selected station using the
     configured sensor trigger count. Defaults: Station 1 = 2,
     Station 2 = 3, Station 3 = 4, Station 4 = 5 triggers. In the
     **Parameters** tab under *Smart station* you can choose the trigger source:
     - **HOME sensor** (default) sends `MOVE N` and counts HOME sensor triggers.
     - **Station k sensor** sends `STATION k N` and counts target station
       sensor triggers `N` times before stopping (requires updated firmware).
     Selecting a station defaults the servo choice to that station's servo;
     you can still choose another servo.
   - **Servo During Run (optional)** — tick the checkbox to open the selected
     servo (1-4) before any conveyor movement (before HOME), keep it open for
     the sequence, and close it after the final move. Leave the checkbox off to
     run without any servo movement. Open/close angles per servo are set in the
     **Control** tab.
5. Click **START SEQUENCE**. The flow is:
   1. Optional: open the selected servo (settle).
   2. Move conveyor to HOME (`D42`).
   3. Dispense from dispenser 1, polling `STATUS_D<id>` until `DONE`, then wait
      the **Pill drop delay** (default `0.5 s`, adjustable on the Main and
      Parameters tabs) before moving the conveyor.
   4. Move conveyor to next HOME carrier, dispense from dispenser 2, repeat.
   5. Final move: **Full loop** (`MOVE N`) or **Smart station** (`MOVE distance`).
   6. Optional: close the selected servo after the final move completes.

`STOP` cancels the active sequence, stops the conveyor and resets the active
dispenser motor. `EMERGENCY STOP` stops the conveyor and sends `RESET_D` to
all online/selected dispensers.

## Control tab (individual components)

The **Control** tab lets you operate each component directly when no sequence
or ping scan is running:

- **Conveyor (Arduino Mega)** — **MOVE LEFT** (hold, reverse jog) and
  **MOVE RIGHT** (hold, forward jog) jog the belt continuously while the button
  is held and stop when released, plus `HOME`, `MOVE n` carriers, `STATION k`
  sensor move, quick `SET_SPEED` PWM update, **Read Conveyor STATUS** (state,
  HOME and station sensors, PWM/target), and **STOP CONVEYOR**. Motion commands
  run in the background and can be aborted with **STOP CONVEYOR**.
- **Servo Motors (D48-D51)** — for each servo 1-4, set separate **Open** and
  **Close** angles (`0-180°`) used by the sequence, or use **Any** with **Set**
  to move to an arbitrary angle. All commands use `SERVO <n> <angle>`.
- **Individual Dispenser Board (RS-485)** — enter a board ID and pills count,
  then **Ping Board**, **Dispense**, **Read Status**, **Reset Motor**, or set
  the board LED (`RED`, `GREEN`, `BLUE`, `YELLOW`, `ORANGE`, `PURPLE`, `WHITE`,
  `OFF`, `NORMAL`).
- **EMERGENCY STOP** — stops the conveyor and resets all online/selected
  dispensers.

Manual controls are disabled while a sequence or ping scan is running, and a
manual operation blocks starting a sequence until it finishes.

## Parameters tab

The **Parameters** tab exposes tunable firmware and PC timing values. Settings
are saved automatically to `%APPDATA%\MedicinePackingMachine\conveyor_dispenser_ui_settings.json`
and reloaded on launch.

**Arduino Mega firmware parameters** (pushed with `Apply to Arduino`, or
automatically at the start of every sequence):

| Parameter | Range | Default | Firmware command |
| --- | --- | --- | --- |
| Motor speed (`PWM`) | 1-255 | 255 | `SET_SPEED` |
| Full rotation carriers | 1-255 | 16 | `SET_CARRIERS` |
| Acceleration | 1-255 | 10 | `SET_ACCEL` |
| Deceleration | 1-255 | 15 | `SET_DECEL` |
| Fast deceleration | 1-255 | 35 | `SET_FAST_DECEL` |
| Ramp interval (`ms`) | 1-1000 | 10 | `SET_RAMP_MS` |
| Carrier edge debounce (`ms`) | 0-5000 | 300 | `SET_EDGE_DEBOUNCE` |
| Sensor watchdog timeout (`ms`) | 1000-120000 | 20000 | `SET_TIMEOUT` |
| Button long press (`ms`) | 100-10000 | 1000 | `SET_LONG_PRESS` |
| Servo idle angle (`deg`) | 0-180 | 0 | `SET_SERVO_IDLE` |
| Servo toggle angle (`deg`) | 0-180 | 90 | `SET_SERVO_TOGGLE` |

**Read from Arduino** fills the firmware fields from the board's `STATUS`
response. The accel/decel/ramp and timing settings require the updated
`station_test_4_conveyor_dispenser` firmware; on older firmware those commands
return `ERR UNKNOWN_CMD`, the UI logs a warning, and the sequence still runs.

**Sequence timing (PC)** values run between serial commands in the host UI:
- Settle after HOME
- Pill drop delay after dispenser `DONE` (default `0.5 s`; adjustable on the Main tab and Parameters tab)
- Settle after each carrier advance (`MOVE 1`)
- Settle after the final move
- Servo open/close settle (after `SERVO` open before any conveyor move and `SERVO` close after final move)
- Status poll interval while waiting for dispenser `DONE`
- Dispenser TX->RX turnaround delay (time for the RS-485 transceiver to switch)
- Conveyor motion timeout

**Dispenser bus / preflight / smart station** values configure preflight checks
and smart station distances:
- Ping retries and ping timeout
- Smart station sensor trigger count for Station 1–4 (defaults `2`, `3`, `4`,
  `5`) and trigger source: **HOME sensor** (`MOVE <count>`) or **Station k
  sensor** (`STATION <k> <count>`). Station k mode stops after the target
  station sensor triggers `<count>` times and requires the updated firmware.
  The manual station sensor control remains available from the **Control** tab.

## Firmware serial protocol (`station_test_4_conveyor_dispenser.cpp`)

Commands are newline-terminated ASCII at `115200` baud:

| Command | Response |
| --- | --- |
| `PING` | `PONG STATION_TEST_4_CONVEYOR_DISPENSER FW=4.0` |
| `STATUS` | `STATUS STATE=... HOME=... ST1=... ST2=... ST3=... ST4=... CARRIERS=... SPEED=... PWM=... TARGET=... ACCEL=... DECEL=... FAST_DECEL=... RAMP_MS=... EDGE_MS=... TIMEOUT_MS=... LONG_MS=... SERVO_IDLE=... SERVO_TOGGLE=...` |
| `SET_SPEED <1-255>` | `OK SET_SPEED <pwm>` |
| `SET_CARRIERS <1-255>` | `OK SET_CARRIERS <n>` |
| `SET_ACCEL <1-255>` | `OK SET_ACCEL <n>` |
| `SET_DECEL <1-255>` | `OK SET_DECEL <n>` |
| `SET_FAST_DECEL <1-255>` | `OK SET_FAST_DECEL <n>` |
| `SET_RAMP_MS <1-1000>` | `OK SET_RAMP_MS <ms>` |
| `SET_EDGE_DEBOUNCE <0-5000>` | `OK SET_EDGE_DEBOUNCE <ms>` |
| `SET_TIMEOUT <1000-120000>` | `OK SET_TIMEOUT <ms>` |
| `SET_LONG_PRESS <100-10000>` | `OK SET_LONG_PRESS <ms>` |
| `SET_SERVO_IDLE <0-180>` | `OK SET_SERVO_IDLE <deg>` |
| `SET_SERVO_TOGGLE <0-180>` | `OK SET_SERVO_TOGGLE <deg>` |
| `HOME` | `OK HOME` then `DONE HOME` |
| `MOVE <n>` | `OK MOVE <n>` then `DONE MOVE <n>` |
| `STATION <1-4> [count]` | `OK STATION <k> [count]` then `DONE STATION <k> [count]` |
| `JOG_LEFT` | `OK JOG_LEFT` (continuous reverse jog; stop with `STOP`) |
| `JOG_RIGHT` | `OK JOG_RIGHT` (continuous forward jog; stop with `STOP`) |
| `STOP` | `OK STOP` then `DONE STOP` |
| `SERVO <1-4> <0-180>` | `OK SERVO <n> <angle>` |

Motion is non-blocking. `DONE` is emitted after the MDD20A ramps down to zero
speed. A sensor watchdog (`SET_TIMEOUT`, default 20 s) stops the conveyor and
reports `ERROR TIMEOUT` if no sensor edge arrives.

## Project layout

- `run.bat` — one-click Conda/Python launcher
- `requirements.txt`, `environment.yml`
- `src/gui_app.py` — tkinter UI
- `src/conveyor_protocol.py` — Arduino Mega serial controller + demo simulator
- `src/dispenser_protocol.py` — RS-485 dispenser controller (from `dispensor_check`)
- `src/sequence_controller.py` — packing sequence state flow
- `tests/test_sequence.py` — unit tests with fake hardware
