# AGENTS.md - Medicine Packing Machine: Conveyor Firmware

## Project Overview
Firmware for the Conveyor and Dispensing Subsystem of an automated Medicine Packing Machine.
- **Platform**: PlatformIO with Arduino Framework (`atmelavr`)
- **Target Hardware**: Arduino Mega 2560 (`megaatmega2560`)
- **Architecture**: Non-blocking finite state machine (FSM) with cooperative multi-tasking

---

## Hardware Configuration & Pinout

### 1. Stepper Motor (Conveyor Drive)
- **Driver**: TB6600
- **Pins**:
  - `DIR_PIN`: 14
  - `PUL_PIN`: 2
  - `ENA_PIN`: -1 (Disabled / Hardwired)

### 2. Linear DC Actuators & Conveyor DC Drivers
- **Station Linear Actuators (Stations 0–3)**: L298N (Dual H-Bridge)
  - **Station 0**: EN `3`, IN1 `22`, IN2 `23`
  - **Station 1**: EN `4`, IN1 `24`, IN2 `25`
  - **Station 2**: EN `5`, IN1 `26`, IN2 `27`
  - **Station 3**: EN `6`, IN1 `28`, IN2 `29`
- **Conveyor DC Motor (IBT-2 / BTS7960 43A High-Current Driver)**:
  - `R_PWM` (Forward PWM): `21`
  - `L_PWM` (Reverse PWM): `20`
  - `R_EN`  (Right Enable): `19`
  - `L_EN`  (Left Enable): `18`
  - **Protection**: Software ramp-up (~250ms) and fast ramp-down (~70ms) dynamic brake to eliminate inrush and inductive back-EMF current spikes.

### 3. Photoelectric Sensors (E18 Infrared)
- **Array Size**: 5 sensors (`photo_sensors[0..4]`)
- **Pins**: `{30, 31, 32, 33, 34}`
- **Assignments**:
  - Sensors `0..3`: Station position / boundary detection
  - Sensor `4` (Index 4): Conveyor belt index / home position sensor

### 4. Communication & Status
- **Serial**: `SerialNode` over USB UART at `115200` baud
- **Status Indicator**: `Blinker` LED indicator

---

## Build & Test Workflows

Using PlatformIO CLI (`pio`):

```bash
# Build main firmware
pio run -e megaatmega2560

# Upload to Arduino Mega 2560
pio run -e megaatmega2560 -t upload

# Run specific unit test / hardware validation environments
pio run -e step_motor_test
pio run -e photo_test
pio run -e comm_test
pio run -e dc_motor_test
pio run -e station_test
pio run -e station_test2
pio run -e station_test_home
pio run -e station_stress_test
pio run -e station_stress_home_test
pio run -e ibt2_test
pio run -e ibt2_raw_test
pio run -e dc_comm_test
```

---

## Coding Standards & Architectural Guidelines

1. **Strictly Non-Blocking Execution**:
   - Never use blocking `delay()` in `loop()` or component updates.
   - Use timer tracking via `millis()` or `micros()` with timestamp deltas.

2. **Array Index Bounds**:
   - `photo_sensors` has 5 elements (indices `0` to `4`). Never access index `5` or beyond.
   - `stations` and `linear_motors` have 4 elements (indices `0` to `3`).

3. **FSM State Transitions**:
   - All motion and station state changes must be governed through the `SystemState` enum (`Home`, `OpenStation_n`, `MoveToStation_n`, `CloseStation_n`).
   - Component state machines (e.g. `Station::StationState`) must be queried before executing actions to avoid mechanical collisions.

4. **Safety & Hardware Limits**:
   - Verify sensor triggers before disengaging or reversing actuator directions.
