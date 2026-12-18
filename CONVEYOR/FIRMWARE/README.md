# Medicine Packing Machine - Conveyor Firmware Pin Map

Target Hardware: **Arduino Mega 2560** (`megaatmega2560`)

## Pin Map

### 1. Motor Driver (Cytron MDD20A)
| Channel | Function | Pin | Notes |
| :--- | :--- | :--- | :--- |
| M1 | `M1_PWM` | `D8` | Conveyor motor PWM |
| M1 | `M1_DIR` | `D22` | Conveyor motor direction |
| M2 | `M2_PWM` | `D9` | Channel 2 PWM (idle) |
| M2 | `M2_DIR` | `D23` | Channel 2 direction (idle) |

### 2. Buttons (Active-Low, `INPUT_PULLUP`)
| Button | Pin | Function |
| :--- | :--- | :--- |
| `BTN_MOVE` | `D53` | Short press: Run Forward continuously<br>Hold (1s): Cycle Run-Stop mode |
| `BTN_STOP` | `D52` | Stop conveyor; when stopped, cycles Servos 1–4 (`0°`) -> All Off (`90°`) |

### 3. Photoelectric Sensors (E18 Infrared)
| Sensor | Pin | Assignment |
| :--- | :--- | :--- |
| Photo 1 | `D38` | Station 1 |
| Photo 2 | `D39` | Station 2 |
| Photo 3 | `D40` | Station 3 |
| Photo 4 | `D41` | Station 4 |
| Photo 5 | `D42` | Home |

### 4. Servo Motors
| Servo | Pin | Idle State | Toggle State |
| :--- | :--- | :--- | :--- |
| Servo 1 | `D48` | `0°` | `90°` |
| Servo 2 | `D49` | `0°` | `90°` |
| Servo 3 | `D50` | `0°` | `90°` |
| Servo 4 | `D51` | `0°` | `90°` |
