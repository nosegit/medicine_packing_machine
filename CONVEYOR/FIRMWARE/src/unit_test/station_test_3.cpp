#include <Arduino.h>
#include "Blinker.h"
#include "MDD20ADriver.h"
#include "E18Sensor.h"

/* Blinker Heartbeat */
Blinker blink;

/*
 * Cytron MDD20A Motor Driver Pin Mapping
 *   Channel 1: PWM1 = D8,  DIR1 = D22
 *   Channel 2: PWM2 = D9,  DIR2 = D23
 */
#define M1_PWM 8
#define M1_DIR 22
#define M2_PWM 9
#define M2_DIR 23

MDD20ADriver motor1(M1_PWM, M1_DIR);
MDD20ADriver motor2(M2_PWM, M2_DIR);

/*
 * Photoelectric Sensor (E18 Infrared)
 *   photo1 = D38
 */
#define PHOTO1_PIN 38
E18Sensor photo1(PHOTO1_PIN);

/*
 * Button Pins (2-button control, active-low)
 *   BTN_MOVE = D53
 *   BTN_STOP = D52
 */
#define BTN_MOVE 53
#define BTN_STOP 52

// Timing & Speed Configuration
const uint8_t       DEFAULT_SPEED_PWM   = 255;   // Forward speed (0 - 255)
const unsigned long DEBOUNCE_MS         = 50;    // Button debounce window
const unsigned long LONG_PRESS_MS       = 1000;  // 1.0s hold threshold for start-stop cycle mode
const unsigned long PAUSE_DURATION_MS   = 1000;  // 1.0s stop wait at sensor in cycle mode
const unsigned long SENSOR_BLANKING_MS  = 500;   // Blanking window after launch to clear sensor

// System Operational Modes
enum class ConveyorMode {
  IDLE,
  RUN_FORWARD,     // Continuous forward run
  CYCLE_RUN_STOP   // Run forward -> stop at sensor -> wait 1s -> repeat
};

enum class CycleSubState {
  MOVING,
  PAUSED
};

ConveyorMode  mode           = ConveyorMode::IDLE;
CycleSubState cycleSubState  = CycleSubState::MOVING;
uint8_t       runSpeedPwm    = DEFAULT_SPEED_PWM;
uint32_t      cycleCount     = 0;

// Timing trackers
unsigned long pauseStartTime       = 0;
unsigned long moveStartTime        = 0;
bool          prevSensorDetected   = false;

// Button debounce & hold state
bool          lastMoveReading      = HIGH;
bool          lastStopReading      = HIGH;
unsigned long lastMoveDebounceTime = 0;
unsigned long lastStopDebounceTime = 0;
bool          moveHeld             = false;
bool          moveLongTriggered    = false;
unsigned long moveDownTime         = 0;

// Helpers
void conveyor_forward(uint8_t speed);
void conveyor_stop();
void start_run_forward();
void start_cycle_run_stop();
void handle_stop_button();
void button_update();
void motion_update();
void serial_update();
void print_status();
void print_help();

void setup() {
  blink.begin();
  Serial.begin(115200);

  // Initialize MDD20A channels (smooth launch, fast ramp-down on sensor stop)
  motor1.begin();
  motor2.begin();
  motor1.setRampRates(10.0f, 15.0f, 35.0f);
  motor2.setRampRates(10.0f, 15.0f, 35.0f);

  // Initialize photoelectric sensor
  photo1.begin();
  prevSensorDetected = photo1.isDetected();

  // Initialize 2 buttons (internal pull-up, active-low)
  pinMode(BTN_MOVE, INPUT_PULLUP);
  pinMode(BTN_STOP, INPUT_PULLUP);

  Serial.println(F("=================================================="));
  Serial.println(F("=== STATION TEST 3 (CYTRON MDD20A CONVEYOR)    ==="));
  Serial.println(F("=================================================="));
  Serial.println(F("Driver : Cytron MDD20A (Conveyor on M1: PWM1=8, DIR1=22 | M2: PWM2=9, DIR2=23 idle)"));
  Serial.println(F("Sensor : Photo1 = D38"));
  Serial.println(F("Buttons: MOVE = D53 | STOP = D52"));
  Serial.println(F("  MOVE (Short) : Run Forward continuously"));
  Serial.println(F("  MOVE (Hold 1s): Run & Stop at Sensor (1s wait loop)"));
  Serial.println(F("  STOP         : Stop Conveyor"));
  Serial.println(F("Serial : 'M'=Run Forward | 'C'=Cycle Stop-1s | 'S'=Stop | 'P'=Status | '?'=Help"));
  Serial.println(F("=================================================="));
}

void loop() {
  blink.update();
  motor1.update();
  motor2.update();
  button_update();
  motion_update();
  serial_update();
}

// ============================================================================
// CONVEYOR MOTOR CONTROL (MDD20A CHANNEL 1)
// ============================================================================
void conveyor_forward(uint8_t speed) {
  motor1.forward(speed);
}

void conveyor_stop() {
  motor1.brake(true);
  mode = ConveyorMode::IDLE;
}

// ============================================================================
// MODE TRANSITIONS
// ============================================================================
void start_run_forward() {
  mode = ConveyorMode::RUN_FORWARD;
  conveyor_forward(runSpeedPwm);
  Serial.println(F(">>> [MODE: RUN FORWARD] Conveyor running continuously."));
}

void start_cycle_run_stop() {
  mode = ConveyorMode::CYCLE_RUN_STOP;
  cycleSubState = CycleSubState::MOVING;
  cycleCount = 0;
  moveStartTime = millis();
  prevSensorDetected = photo1.isDetected();
  conveyor_forward(runSpeedPwm);
  Serial.println(F(">>> [MODE: CYCLE RUN-STOP] Hold detected -> Running to Photo1, 1s pause loop..."));
}

void handle_stop_button() {
  conveyor_stop();
  Serial.println(F(">>> [STOP] Conveyor stopped."));
}

// ============================================================================
// NON-BLOCKING BUTTON CONTROLLER (2 BUTTONS: D53 MOVE, D52 STOP)
// ============================================================================
void button_update() {
  unsigned long now = millis();

  bool moveReading = digitalRead(BTN_MOVE);
  if (moveReading != lastMoveReading && (now - lastMoveDebounceTime >= DEBOUNCE_MS)) {
    lastMoveDebounceTime = now;
    lastMoveReading = moveReading;

    if (moveReading == LOW) {
      moveHeld = true;
      moveDownTime = now;
      moveLongTriggered = false;
    } else {
      if (moveHeld && !moveLongTriggered) {
        start_run_forward();
      }
      moveHeld = false;
    }
  } else if (moveHeld && !moveLongTriggered && (now - moveDownTime >= LONG_PRESS_MS)) {
    moveLongTriggered = true;
    start_cycle_run_stop();
  }

  bool stopReading = digitalRead(BTN_STOP);
  if (stopReading != lastStopReading && (now - lastStopDebounceTime >= DEBOUNCE_MS)) {
    lastStopDebounceTime = now;
    lastStopReading = stopReading;
    if (stopReading == LOW) {
      handle_stop_button();
    }
  }
}

// ============================================================================
// NON-BLOCKING MOTION & SENSOR LOOP
// ============================================================================
void motion_update() {
  bool currentDetected = photo1.isDetected();
  bool sensorTriggered = (!prevSensorDetected && currentDetected);

  if (mode == ConveyorMode::CYCLE_RUN_STOP) {
    unsigned long now = millis();

    if (cycleSubState == CycleSubState::MOVING) {
      if (sensorTriggered && (now - moveStartTime >= SENSOR_BLANKING_MS)) {
        motor1.brake(true);
        cycleCount++;
        pauseStartTime = now;
        cycleSubState = CycleSubState::PAUSED;

        Serial.print(F(">>> [CYCLE #"));
        Serial.print(cycleCount);
        Serial.println(F("] Sensor reached -> Stopped, waiting 1s..."));
      }
    } else if (cycleSubState == CycleSubState::PAUSED) {
      if (now - pauseStartTime >= PAUSE_DURATION_MS) {
        moveStartTime = now;
        cycleSubState = CycleSubState::MOVING;
        conveyor_forward(runSpeedPwm);

        Serial.print(F(">>> [CYCLE #"));
        Serial.print(cycleCount + 1);
        Serial.println(F("] 1s wait done -> Moving forward..."));
      }
    }
  }

  prevSensorDetected = currentDetected;
}

// ============================================================================
// SERIAL MONITOR DIAGNOSTICS (OPTIONAL)
// ============================================================================
void print_status() {
  Serial.print(F("Mode: "));
  switch (mode) {
    case ConveyorMode::IDLE:
      Serial.print(F("IDLE"));
      break;
    case ConveyorMode::RUN_FORWARD:
      Serial.print(F("RUN_FORWARD"));
      break;
    case ConveyorMode::CYCLE_RUN_STOP:
      Serial.print(F("CYCLE_RUN_STOP ("));
      Serial.print(cycleSubState == CycleSubState::MOVING ? F("MOVING") : F("PAUSED"));
      Serial.print(F(")"));
      break;
  }
  Serial.print(F(" | Photo1(D38): "));
  Serial.print(photo1.isDetected() ? F("DET") : F("---"));
  Serial.print(F(" | M1 PWM: "));
  Serial.print(motor1.getCurrentSpeed());
  Serial.print(F(" | Cycles: "));
  Serial.println(cycleCount);
}

void print_help() {
  Serial.println(F("--- Serial Commands ---"));
  Serial.println(F(" 'M' / 'm' : Run Forward continuously"));
  Serial.println(F(" 'C' / 'c' : Cycle Run-Stop at Sensor (1s wait loop)"));
  Serial.println(F(" 'S' / 's' : Stop Conveyor"));
  Serial.println(F(" 'P' / 'p' : Print Status & Photo1"));
  Serial.println(F(" '?'       : Print Help"));
}

void serial_update() {
  if (Serial.available() > 0) {
    char c = Serial.read();
    if (c == 'M' || c == 'm') {
      start_run_forward();
    } else if (c == 'C' || c == 'c') {
      start_cycle_run_stop();
    } else if (c == 'S' || c == 's') {
      handle_stop_button();
    } else if (c == 'P' || c == 'p') {
      print_status();
    } else if (c == '?') {
      print_help();
    }
  }
}
