#include <Arduino.h>
#include <Servo.h>
#include <stddef.h>
#include "Blinker.h"
#include "MDD20ADriver.h"
#include "E18Sensor.h"

/*
 * Persistent In-Memory Crash Log (.noinit SRAM)
 * Survives USB/DTR hardware resets as long as the MCU remains powered.
 * Records total runtime and cycles completed before a safety timeout stop.
 */
static const uint32_t CRASH_LOG_MAGIC = 0x43525348UL; // "CRSH"

struct CrashLog {
  uint32_t magic;            // Signature to distinguish valid SRAM from cold-boot noise
  uint32_t totalRuntimeSec;  // Total runtime before fail (seconds)
  uint32_t cyclesCompleted;  // Completed cycles before fail
  uint16_t stallDurationSec; // Watchdog timeout duration without signal change
  uint8_t  failMode;         // 1 = RUN_FORWARD, 2 = CYCLE_RUN_STOP
  uint8_t  valid;            // 1 = crash logged, 0 = clean
  uint32_t checksum;         // Integrity checksum across fields
};

CrashLog lastCrash __attribute__((section(".noinit")));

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
 * Servo Motors (4 servos, individual toggle)
 *   SERVO_PINS = D48, D49, D50, D51
 *   Idle (OFF) = 90 deg, Toggle (ON) = 0 deg
 */
const uint8_t NUM_SERVOS = 4;
const uint8_t SERVO_PINS[NUM_SERVOS] = {48, 49, 50, 51};
Servo servos[NUM_SERVOS];
const uint8_t SERVO_IDLE_DEG   = 90;
const uint8_t SERVO_TOGGLE_DEG = 0;
uint8_t servoStepIndex = NUM_SERVOS; // 0..3 = active servo, NUM_SERVOS = all off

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
const unsigned long SAFETY_TIMEOUT_MS   = 1700; // 5.0s safety timeout if sensor signal doesn't change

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
unsigned long runStartTime         = 0;
unsigned long pauseStartTime       = 0;
unsigned long moveStartTime        = 0;
unsigned long lastSignalChangeTime = 0;
bool          prevSensorDetected   = false;

// Button debounce & hold state
bool          lastMoveRaw          = HIGH;
bool          moveStableState      = HIGH;
bool          lastStopRaw          = HIGH;
bool          stopStableState      = HIGH;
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
void cycle_servo_angle();
void record_safety_timeout(unsigned long now);
bool update_debounced_button(uint8_t pin, bool &lastRaw, bool &stableState,
                             unsigned long &lastChangeTime, unsigned long now);
void button_update();
void motion_update();
void serial_update();
void print_status();
void print_help();
void print_formatted_time(unsigned long ms);
void print_crash_log();
void reset_crash_log();
void clear_crash_log_data();
void init_crash_log_sram();
uint32_t compute_crash_log_checksum(const CrashLog& log);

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

  // Initialize 4 servos on D48-D51 at idle (90 degrees)
  for (uint8_t i = 0; i < NUM_SERVOS; i++) {
    servos[i].attach(SERVO_PINS[i]);
    servos[i].write(SERVO_IDLE_DEG);
  }

  Serial.println(F("=================================================="));
  Serial.println(F("=== STATION TEST 3 (CYTRON MDD20A CONVEYOR)    ==="));
  Serial.println(F("=================================================="));
  Serial.println(F("Driver : Cytron MDD20A (Conveyor on M1: PWM1=8, DIR1=22 | M2: PWM2=9, DIR2=23 idle)"));
  Serial.println(F("Sensor : Photo1 = D38"));
  Serial.println(F("Servos : D48, D49, D50, D51"));
  Serial.println(F("Buttons: MOVE = D53 | STOP = D52"));
  Serial.println(F("  MOVE (Short) : Run Forward continuously (safety disabled)"));
  Serial.println(F("  MOVE (Hold 1s): Run & Stop at Sensor (1s wait loop, safety active)"));
  Serial.println(F("  STOP         : Stop Conveyor (cycles Servos 1..4 -> All Off when stopped)"));
  Serial.println(F("  Safety       : Auto-stop & log fail time if Photo1 has no signal change (Cycle mode only)"));
  Serial.println(F("Serial : 'M'=Run Fwd | 'C'=Cycle | 'S'=Stop | 'P'=Status | 'L'=Crash Log | 'R'=Clear Log | '?'=Help"));
  Serial.println(F("=================================================="));

  init_crash_log_sram();
  if (lastCrash.valid == 1) {
    Serial.println(F(">>> [SRAM LOG PRESERVED] Unread crash log recovered after reset:"));
    print_crash_log();
  }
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
  unsigned long now = millis();
  mode = ConveyorMode::RUN_FORWARD;
  cycleCount = 0;
  runStartTime = now;
  lastSignalChangeTime = now;
  prevSensorDetected = photo1.isDetected();
  clear_crash_log_data();
  conveyor_forward(runSpeedPwm);
  Serial.println(F(">>> [MODE: RUN FORWARD] Conveyor running continuously (safety disabled)."));
}

void start_cycle_run_stop() {
  unsigned long now = millis();
  mode = ConveyorMode::CYCLE_RUN_STOP;
  cycleSubState = CycleSubState::MOVING;
  cycleCount = 0;
  runStartTime = now;
  moveStartTime = now;
  lastSignalChangeTime = now;
  prevSensorDetected = photo1.isDetected();
  clear_crash_log_data();
  conveyor_forward(runSpeedPwm);
  Serial.println(F(">>> [MODE: CYCLE RUN-STOP] Hold detected -> Running to Photo1, 1s pause loop (10s safety active)..."));
}

void cycle_servo_angle() {
  servoStepIndex = (servoStepIndex + 1) % (NUM_SERVOS + 1);
  for (uint8_t i = 0; i < NUM_SERVOS; i++) {
    uint8_t angle = (i == servoStepIndex) ? SERVO_TOGGLE_DEG : SERVO_IDLE_DEG;
    servos[i].write(angle);
  }
  if (servoStepIndex < NUM_SERVOS) {
    Serial.print(F(">>> [SERVOS] Servo "));
    Serial.print(servoStepIndex + 1);
    Serial.println(F(" ON (0 deg), others OFF (90 deg)"));
  } else {
    Serial.println(F(">>> [SERVOS] All OFF (90 deg)"));
  }
}

void handle_stop_button() {
  bool wasStopped = (mode == ConveyorMode::IDLE && motor1.getCurrentSpeed() == 0);
  moveHeld = false;
  moveLongTriggered = false;
  conveyor_stop();
  Serial.println(F(">>> [STOP] Conveyor stopped."));
  if (wasStopped) {
    cycle_servo_angle();
  } else {
    Serial.println(F(">>> [SERVO] Angle unchanged (conveyor was running)."));
  }
}

void record_safety_timeout(unsigned long now) {
  unsigned long failRuntimeMs = now - runStartTime;
  uint8_t failedInMode = static_cast<uint8_t>(mode);
  uint16_t stallSec = (uint16_t)((now - lastSignalChangeTime) / 1000UL);

  conveyor_stop();

  lastCrash.magic = CRASH_LOG_MAGIC;
  lastCrash.totalRuntimeSec = (uint32_t)(failRuntimeMs / 1000UL);
  lastCrash.cyclesCompleted = cycleCount;
  lastCrash.stallDurationSec = stallSec;
  lastCrash.failMode = failedInMode;
  lastCrash.valid = 1;
  lastCrash.checksum = compute_crash_log_checksum(lastCrash);

  print_crash_log();
}

// ============================================================================
// NON-BLOCKING BUTTON CONTROLLER (2 BUTTONS: D53 MOVE, D52 STOP)
// ============================================================================
bool update_debounced_button(uint8_t pin, bool &lastRaw, bool &stableState,
                             unsigned long &lastChangeTime, unsigned long now) {
  bool raw = digitalRead(pin);
  if (raw != lastRaw) {
    lastRaw = raw;
    lastChangeTime = now;
  }

  // Only accept a state change after the input remains stable for DEBOUNCE_MS
  if ((now - lastChangeTime >= DEBOUNCE_MS) && (raw != stableState)) {
    stableState = raw;
    return true;
  }
  return false;
}

void button_update() {
  unsigned long now = millis();

  if (update_debounced_button(BTN_STOP, lastStopRaw, stopStableState, lastStopDebounceTime, now)) {
    if (stopStableState == LOW) {
      handle_stop_button();
    }
  }

  if (update_debounced_button(BTN_MOVE, lastMoveRaw, moveStableState, lastMoveDebounceTime, now)) {
    if (moveStableState == LOW) {
      if (stopStableState != LOW) {
        moveHeld = true;
        moveDownTime = now;
        moveLongTriggered = false;
      }
    } else {
      if (moveHeld && !moveLongTriggered && (stopStableState != LOW)) {
        start_run_forward();
      }
      moveHeld = false;
    }
  } else if (moveHeld && !moveLongTriggered && (stopStableState != LOW) &&
             (now - moveDownTime >= LONG_PRESS_MS)) {
    moveLongTriggered = true;
    start_cycle_run_stop();
  }
}

// ============================================================================
// NON-BLOCKING MOTION & SENSOR LOOP
// ============================================================================
void motion_update() {
  unsigned long now = millis();
  bool currentDetected = photo1.isDetected();
  bool signalChanged   = (currentDetected != prevSensorDetected);
  bool sensorTriggered = (!prevSensorDetected && currentDetected);

  if (signalChanged) {
    lastSignalChangeTime = now;
  }

  bool isSafetyActive = (mode == ConveyorMode::CYCLE_RUN_STOP && cycleSubState == CycleSubState::MOVING);

  // Safety watchdog: stop & log fail time if Photo1 has no signal change while moving in cycle mode
  if (isSafetyActive && (now - lastSignalChangeTime >= SAFETY_TIMEOUT_MS)) {
    record_safety_timeout(now);
    prevSensorDetected = currentDetected;
    return;
  }

  if (mode == ConveyorMode::CYCLE_RUN_STOP) {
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
        lastSignalChangeTime = now;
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
  Serial.print(F(" | Servos(D48-D51): "));
  if (servoStepIndex < NUM_SERVOS) {
    Serial.print(F("S"));
    Serial.print(servoStepIndex + 1);
    Serial.print(F(" ON (0 deg)"));
  } else {
    Serial.print(F("ALL OFF (90 deg)"));
  }
  Serial.print(F(" | Cycles: "));
  Serial.print(cycleCount);

  if (mode == ConveyorMode::RUN_FORWARD || mode == ConveyorMode::CYCLE_RUN_STOP) {
    unsigned long now = millis();
    Serial.print(F(" | Runtime: "));
    print_formatted_time(now - runStartTime);
    if (mode == ConveyorMode::CYCLE_RUN_STOP && cycleSubState == CycleSubState::MOVING) {
      Serial.print(F(" [Watchdog: "));
      Serial.print((now - lastSignalChangeTime) / 1000.0f, 1);
      Serial.print(F("s/10s]"));
    }
  }
  Serial.println();

  if (lastCrash.valid == 1) {
    Serial.print(F("Last Crash Log: Total Runtime = "));
    print_formatted_time((unsigned long)lastCrash.totalRuntimeSec * 1000UL);
    Serial.print(F(" | Cycles Completed = "));
    Serial.print(lastCrash.cyclesCompleted);
    Serial.println(F(" (Press 'L' for full report)"));
  }
}

void print_help() {
  Serial.println(F("--- Serial Commands ---"));
  Serial.println(F(" 'M' / 'm' : Run Forward continuously"));
  Serial.println(F(" 'C' / 'c' : Cycle Run-Stop at Sensor (1s wait loop)"));
  Serial.println(F(" 'S' / 's' : Stop Conveyor"));
  Serial.println(F(" 'L' / 'l' : Show LAST CRASH LOG (Fail time & cycles before crash)"));
  Serial.println(F(" 'R' / 'r' : Reset / Clear Crash Log"));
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
    } else if (c == 'L' || c == 'l') {
      print_crash_log();
    } else if (c == 'R' || c == 'r') {
      reset_crash_log();
    } else if (c == 'P' || c == 'p') {
      print_status();
    } else if (c == '?') {
      print_help();
    }
  }
}

// ============================================================================
// PERSISTENT CRASH LOG & TIME FORMATTING (.noinit SRAM)
// ============================================================================
uint32_t compute_crash_log_checksum(const CrashLog& log) {
  uint32_t h = 2166136261UL;
  const uint8_t* p = reinterpret_cast<const uint8_t*>(&log);
  size_t len = offsetof(CrashLog, checksum);
  for (size_t i = 0; i < len; i++) {
    h ^= p[i];
    h *= 16777619UL;
  }
  return h;
}

void clear_crash_log_data() {
  lastCrash.magic = CRASH_LOG_MAGIC;
  lastCrash.totalRuntimeSec = 0;
  lastCrash.cyclesCompleted = 0;
  lastCrash.stallDurationSec = 0;
  lastCrash.failMode = 0;
  lastCrash.valid = 0;
  lastCrash.checksum = compute_crash_log_checksum(lastCrash);
}

void init_crash_log_sram() {
  if (lastCrash.magic != CRASH_LOG_MAGIC ||
      lastCrash.checksum != compute_crash_log_checksum(lastCrash) ||
      lastCrash.valid > 1) {
    clear_crash_log_data();
  }
}

void reset_crash_log() {
  clear_crash_log_data();
  Serial.println(F(">>> Crash report RESET / CLEARED (system clean)."));
}

void print_formatted_time(unsigned long ms) {
  unsigned long totalSec = ms / 1000UL;
  unsigned long hours = totalSec / 3600UL;
  unsigned long minutes = (totalSec % 3600UL) / 60UL;
  unsigned long seconds = totalSec % 60UL;

  if (hours > 0) {
    Serial.print(hours);
    Serial.print(F(" hr "));
  }
  Serial.print(minutes);
  Serial.print(F(" min "));
  Serial.print(seconds);
  Serial.print(F(" sec"));
}

void print_crash_log() {
  Serial.println();
  Serial.println(F("=================================================================="));
  Serial.println(F("===================== [LAST CRASH REPORT LOG] ===================="));
  Serial.println(F("=================================================================="));
  if (lastCrash.valid == 1) {
    Serial.print(F(">>> MODE AT FAIL              : "));
    if (lastCrash.failMode == static_cast<uint8_t>(ConveyorMode::RUN_FORWARD)) {
      Serial.println(F("RUN_FORWARD"));
    } else if (lastCrash.failMode == static_cast<uint8_t>(ConveyorMode::CYCLE_RUN_STOP)) {
      Serial.println(F("CYCLE_RUN_STOP"));
    } else {
      Serial.println(F("UNKNOWN"));
    }
    Serial.print(F(">>> TOTAL TIME BEFORE CRASH   : "));
    print_formatted_time((unsigned long)lastCrash.totalRuntimeSec * 1000UL);
    Serial.print(F(" ("));
    Serial.print(lastCrash.totalRuntimeSec);
    Serial.println(F(" total seconds)"));
    Serial.print(F(">>> TOTAL CYCLES COMPLETED    : "));
    Serial.println(lastCrash.cyclesCompleted);
    Serial.print(F(">>> FAILED ON CYCLE NUMBER    : #"));
    Serial.println(lastCrash.cyclesCompleted + 1);
    Serial.print(F(">>> TIMEOUT DURATION AT STALL : "));
    Serial.print(lastCrash.stallDurationSec);
    Serial.println(F(" seconds without signal change"));
    Serial.println(F(">>> REASON                    : Photo1 (D38) signal did not change within 10s"));
  } else {
    Serial.println(F(">>> No crash recorded in memory (system clean)."));
  }
  Serial.println(F("=================================================================="));
  Serial.println();
}
