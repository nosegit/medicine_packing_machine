#include <Arduino.h>
#include <Servo.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include "Blinker.h"
#include "MDD20ADriver.h"
#include "E18Sensor.h"

/*
 * Station Test 4 Conveyor + Dispenser - PC-Controlled Firmware
 *
 * Based on station_test_3.cpp (Cytron MDD20A conveyor driver) and the
 * conveyor pin map in CONVEYOR/FIRMWARE/README.md.
 *
 * Serial protocol (USB Serial @ 115200, newline terminated):
 *   PING                     -> PONG STATION_TEST_4_CONVEYOR_DISPENSER FW=4.0
 *   STATUS                   -> STATUS STATE=... HOME=... ST1=... ...
 *   SET_SPEED <pwm>          -> OK SET_SPEED <pwm>
 *   SET_CARRIERS <n>         -> OK SET_CARRIERS <n>
 *   SET_ACCEL <n>            -> OK SET_ACCEL <n>
 *   SET_DECEL <n>            -> OK SET_DECEL <n>
 *   SET_FAST_DECEL <n>       -> OK SET_FAST_DECEL <n>
 *   SET_RAMP_MS <ms>         -> OK SET_RAMP_MS <ms>
 *   SET_EDGE_DEBOUNCE <ms>   -> OK SET_EDGE_DEBOUNCE <ms>
 *   SET_TIMEOUT <ms>         -> OK SET_TIMEOUT <ms>
 *   SET_LONG_PRESS <ms>      -> OK SET_LONG_PRESS <ms>
 *   SET_SERVO_IDLE <deg>     -> OK SET_SERVO_IDLE <deg>
 *   SET_SERVO_TOGGLE <deg>   -> OK SET_SERVO_TOGGLE <deg>
 *   HOME                     -> OK HOME      ... DONE HOME
 *   MOVE <n>                 -> OK MOVE <n>  ... DONE MOVE <n>
 *   STATION <1..4> [count]   -> OK STATION <k> [count] ... DONE STATION <k> [count]
 *   JOG_LEFT                 -> OK JOG_LEFT  (continuous reverse; stop with STOP)
 *   JOG_RIGHT                -> OK JOG_RIGHT (continuous forward; stop with STOP)
 *   STOP                     -> OK STOP      ... DONE STOP
 *   SERVO <1..4> <0..180>    -> OK SERVO <n> <angle>
 *   ? / HELP                 -> HELP ...
 *
 * Motion is non-blocking. DONE is emitted only after the MDD20A has
 * ramped down to zero speed so the carrier is settled before dispensing.
 */

#define FW_VERSION "4.0"

/* Blinker Heartbeat */
Blinker blink;

/*
 * Cytron MDD20A Motor Driver Pin Mapping
 *   Channel 1 (Conveyor): PWM1 = D8,  DIR1 = D22
 *   Channel 2 (Idle)    : PWM2 = D9,  DIR2 = D23
 */
#define M1_PWM 8
#define M1_DIR 22
#define M2_PWM 9
#define M2_DIR 23

MDD20ADriver motor1(M1_PWM, M1_DIR);
MDD20ADriver motor2(M2_PWM, M2_DIR);

/*
 * Photoelectric Sensors (E18 Infrared, active LOW)
 *   Photo 1 = D38 (Station 1)
 *   Photo 2 = D39 (Station 2)
 *   Photo 3 = D40 (Station 3)
 *   Photo 4 = D41 (Station 4)
 *   Photo 5 = D42 (Home / carrier index)
 */
const uint8_t NUM_STATIONS = 4;
const uint8_t STATION_PINS[NUM_STATIONS] = {38, 39, 40, 41};
const uint8_t HOME_PIN = 42;

E18Sensor stationSensors[NUM_STATIONS] = {
  E18Sensor(STATION_PINS[0]),
  E18Sensor(STATION_PINS[1]),
  E18Sensor(STATION_PINS[2]),
  E18Sensor(STATION_PINS[3])
};
E18Sensor homeSensor(HOME_PIN);

/*
 * Servo Motors (individual toggle / diagnostic)
 *   SERVO_PINS = D48, D49, D50, D51
 *   Idle (OFF) = 0 deg, Toggle (ON) = 90 deg  (per README pin map)
 */
const uint8_t NUM_SERVOS = 4;
const uint8_t SERVO_PINS[NUM_SERVOS] = {48, 49, 50, 51};
const uint8_t DEFAULT_SERVO_IDLE_DEG = 0;
const uint8_t DEFAULT_SERVO_TOGGLE_DEG = 90;
Servo servos[NUM_SERVOS];
uint8_t servoStepIndex = NUM_SERVOS; // 0..3 = active servo, NUM_SERVOS = all off

/*
 * Button Pins (2-button control, active-low, INPUT_PULLUP)
 *   BTN_MOVE = D53 : short press = move 1 carrier, hold 1s = full rotation
 *   BTN_STOP = D52 : stop conveyor (cancels active motion)
 */
#define BTN_MOVE 53
#define BTN_STOP 52

// Configuration (runtime-adjustable via serial SET_* commands)
const uint8_t       DEFAULT_SPEED_PWM            = 255;   // Forward speed (0 - 255)
const uint8_t       DEFAULT_FULL_ROTATION        = 16;    // Default carriers per full rotation
const uint8_t       DEFAULT_ACCEL_RATE           = 10;    // PWM units per ramp interval
const uint8_t       DEFAULT_DECEL_RATE           = 15;
const uint8_t       DEFAULT_FAST_DECEL_RATE      = 35;
const unsigned long DEFAULT_RAMP_INTERVAL_MS     = 10;    // Ramp update interval
const unsigned long DEBOUNCE_MS                  = 50;    // Button debounce window
const unsigned long DEFAULT_LONG_PRESS_MS        = 1000;  // Button hold threshold
const unsigned long DEFAULT_SAFETY_TIMEOUT_MS    = 20000; // Stop if no sensor event for 20s
const unsigned long DEFAULT_EDGE_DEBOUNCE_MS     = 300;   // Minimum spacing between carrier edges

// Motion state
enum class MotionState {
  IDLE,
  MOVING,
  STOPPING
};

enum class MotionKind {
  NONE,
  HOME,
  MOVE,
  STATION,
  JOG_LEFT,
  JOG_RIGHT
};

MotionState motionState      = MotionState::IDLE;
MotionKind  motionKind       = MotionKind::NONE;
uint8_t     targetCarriers   = 0;
uint8_t     passedCarriers   = 0;
uint8_t     targetStation    = 1;   // 1..4
uint8_t     runSpeedPwm      = DEFAULT_SPEED_PWM;
uint8_t     fullRotationCarriers = DEFAULT_FULL_ROTATION;
uint8_t     accelRate        = DEFAULT_ACCEL_RATE;
uint8_t     decelRate        = DEFAULT_DECEL_RATE;
uint8_t     fastDecelRate    = DEFAULT_FAST_DECEL_RATE;
unsigned long rampIntervalMs = DEFAULT_RAMP_INTERVAL_MS;
unsigned long edgeDebounceMs = DEFAULT_EDGE_DEBOUNCE_MS;
unsigned long safetyTimeoutMs = DEFAULT_SAFETY_TIMEOUT_MS;
unsigned long longPressMs    = DEFAULT_LONG_PRESS_MS;
uint8_t     servoIdleDeg     = DEFAULT_SERVO_IDLE_DEG;
uint8_t     servoToggleDeg   = DEFAULT_SERVO_TOGGLE_DEG;

bool          prevSensorDetected = false;
bool          edgeArmed          = false;
unsigned long lastEdgeTime       = 0;
unsigned long lastSensorEventTime = 0;

char pendingResultMsg[48] = "";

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

// Serial command buffer
char   cmdBuffer[96];
uint8_t cmdLen = 0;

// Function declarations
void conveyor_forward(uint8_t speed);
void conveyor_stop();
bool readActiveSensor();
void beginMotion(MotionKind kind, uint8_t carriers, uint8_t station,
                 const char *okCmd, const char *doneMsg);
void startJog(bool reverseDir);
void completeMotion();
void handleStopCommand();
void handleStopButton();
void cancelByButton();
void motion_update();
void serial_update();
void processCommand(char *line);
void printStatus();
void printHelp();
void cycleServoAngle();
void applyServoAngles();
void button_update();
bool update_debounced_button(uint8_t pin, bool &lastRaw, bool &stableState,
                             unsigned long &lastChangeTime, unsigned long now);
bool readLongArg(long minValue, long maxValue, long &value);
const char *stateName();

void setup() {
  blink.begin();
  Serial.begin(115200);

  // MDD20A channels (smooth launch, fast ramp-down on sensor stop)
  motor1.begin();
  motor2.begin();
  motor1.setRampInterval(rampIntervalMs);
  motor2.setRampInterval(rampIntervalMs);
  motor1.setRampRates(accelRate, decelRate, fastDecelRate);
  motor2.setRampRates(accelRate, decelRate, fastDecelRate);

  // Photoelectric sensors
  for (uint8_t i = 0; i < NUM_STATIONS; i++) {
    stationSensors[i].begin();
  }
  homeSensor.begin();
  prevSensorDetected = homeSensor.isDetected();

  // Buttons (internal pull-up, active-low)
  pinMode(BTN_MOVE, INPUT_PULLUP);
  pinMode(BTN_STOP, INPUT_PULLUP);

  // Servos start idle
  for (uint8_t i = 0; i < NUM_SERVOS; i++) {
    servos[i].attach(SERVO_PINS[i]);
    servos[i].write(servoIdleDeg);
  }

  Serial.println(F("=================================================="));
  Serial.println(F("=== STATION TEST 4 CONVEYOR + DISPENSER        ==="));
  Serial.println(F("=================================================="));
  Serial.println(F("Driver : Cytron MDD20A (M1: PWM=D8, DIR=D22 | M2: PWM=D9, DIR=D23 idle)"));
  Serial.println(F("Sensors: Station1-4 = D38,D39,D40,D41 | Home = D42"));
  Serial.println(F("Servos : D48, D49, D50, D51 (idle 0 deg, toggle 90 deg)"));
  Serial.println(F("Buttons: MOVE = D53 (short=1 carrier, hold 1s=full rotation) | STOP = D52"));
  Serial.println(F("Serial : PING | STATUS | HOME | MOVE <n> | STATION <1-4> [count] | JOG_LEFT | JOG_RIGHT | STOP | SET_SPEED <pwm> | ?"));
  Serial.println(F("Ready."));

  printStatus();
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
// MOTOR CONTROL
// ============================================================================
void conveyor_forward(uint8_t speed) {
  motor1.forward(speed);
}

void conveyor_stop() {
  motor1.brake(true);
}

// ============================================================================
// MOTION CONTROL
// ============================================================================
const char *stateName() {
  switch (motionState) {
    case MotionState::IDLE:     return "IDLE";
    case MotionState::STOPPING: return "STOPPING";
    case MotionState::MOVING:
      switch (motionKind) {
        case MotionKind::HOME:      return "HOMING";
        case MotionKind::MOVE:      return "MOVING";
        case MotionKind::STATION:   return "MOVING_STATION";
        case MotionKind::JOG_LEFT:  return "JOG_LEFT";
        case MotionKind::JOG_RIGHT: return "JOG_RIGHT";
        default:                    return "MOVING";
      }
    default: return "UNKNOWN";
  }
}

bool readActiveSensor() {
  if (motionKind == MotionKind::STATION && targetStation >= 1 && targetStation <= NUM_STATIONS) {
    return stationSensors[targetStation - 1].isDetected();
  }
  return homeSensor.isDetected();
}

void beginMotion(MotionKind kind, uint8_t carriers, uint8_t station,
                 const char *okCmd, const char *doneMsg) {
  motionKind = kind;
  targetCarriers = carriers;
  passedCarriers = 0;
  targetStation = station;
  motionState = MotionState::MOVING;

  strncpy(pendingResultMsg, doneMsg, sizeof(pendingResultMsg) - 1);
  pendingResultMsg[sizeof(pendingResultMsg) - 1] = '\0';

  // Edge arming: if sensor is already blocked, wait for it to clear before
  // counting the next rising edge; if clear, arm immediately.
  bool det = readActiveSensor();
  prevSensorDetected = det;
  edgeArmed = !det;

  unsigned long now = millis();
  lastEdgeTime = now;
  lastSensorEventTime = now;

  conveyor_forward(runSpeedPwm);

  Serial.print(F("OK "));
  Serial.println(okCmd);
  if (kind == MotionKind::STATION) {
    Serial.print(F("INFO MOVING_TO_STATION "));
    Serial.print(station);
    Serial.print(F(" TRIGGERS "));
    Serial.println(carriers);
  } else {
    Serial.print(F("INFO MOVE_CARRIERS "));
    Serial.println(carriers);
  }
}

void startJog(bool reverseDir) {
  if (motionState == MotionState::STOPPING) {
    Serial.println(F("ERR BUSY"));
    return;
  }
  if (motionState == MotionState::MOVING &&
      motionKind != MotionKind::JOG_LEFT &&
      motionKind != MotionKind::JOG_RIGHT) {
    Serial.println(F("ERR BUSY"));
    return;
  }

  motionKind = reverseDir ? MotionKind::JOG_LEFT : MotionKind::JOG_RIGHT;
  targetCarriers = 0;
  passedCarriers = 0;
  pendingResultMsg[0] = '\0';
  motionState = MotionState::MOVING;

  if (reverseDir) {
    motor1.reverse(runSpeedPwm);
  } else {
    motor1.forward(runSpeedPwm);
  }

  Serial.print(F("OK "));
  Serial.println(reverseDir ? F("JOG_LEFT") : F("JOG_RIGHT"));
}

void completeMotion() {
  if (motionState != MotionState::MOVING) return;
  // Fast ramp-down to zero; DONE is emitted once speed reaches zero.
  motor1.brake(true);
  motionState = MotionState::STOPPING;
}

void handleStopCommand() {
  if (motionState == MotionState::MOVING) {
    motionKind = MotionKind::NONE;
    strncpy(pendingResultMsg, "DONE STOP", sizeof(pendingResultMsg) - 1);
    pendingResultMsg[sizeof(pendingResultMsg) - 1] = '\0';
    motor1.brake(true);
    motionState = MotionState::STOPPING;
    Serial.println(F("OK STOP"));
  } else if (motionState == MotionState::STOPPING) {
    if (pendingResultMsg[0] == '\0') {
      strncpy(pendingResultMsg, "DONE STOP", sizeof(pendingResultMsg) - 1);
      pendingResultMsg[sizeof(pendingResultMsg) - 1] = '\0';
    }
    Serial.println(F("OK STOP"));
  } else {
    Serial.println(F("OK STOP"));
    Serial.println(F("DONE STOP"));
  }
}

void cancelByButton() {
  if (motionState == MotionState::MOVING) {
    // Keep motionKind so readActiveSensor is not queried during STOPPING.
    strncpy(pendingResultMsg, "ERROR CANCELLED", sizeof(pendingResultMsg) - 1);
    pendingResultMsg[sizeof(pendingResultMsg) - 1] = '\0';
    motionKind = MotionKind::NONE;
    motor1.brake(true);
    motionState = MotionState::STOPPING;
    Serial.println(F("INFO STOP_BUTTON"));
  } else if (motionState == MotionState::IDLE) {
    // While idle, STOP cycles servos (same diagnostic behavior as station_test_3)
    cycleServoAngle();
  }
}

void motion_update() {
  unsigned long now = millis();

  if (motionState == MotionState::STOPPING) {
    if (motor1.getCurrentSpeed() == 0) {
      motionState = MotionState::IDLE;
      motionKind = MotionKind::NONE;
      if (pendingResultMsg[0] != '\0') {
        Serial.println(pendingResultMsg);
        pendingResultMsg[0] = '\0';
      }
    }
    return;
  }

  if (motionState != MotionState::MOVING) return;

  // Manual jog (JOG_LEFT / JOG_RIGHT) runs continuously until STOP.
  // It ignores carrier sensors and the sensor watchdog.
  if (motionKind == MotionKind::JOG_LEFT || motionKind == MotionKind::JOG_RIGHT) {
    return;
  }

  bool det = readActiveSensor();

  if (det) {
    // Rising edge detection with arming and debounce
    if (!prevSensorDetected && edgeArmed && (now - lastEdgeTime >= edgeDebounceMs)) {
      lastEdgeTime = now;
      lastSensorEventTime = now;
      edgeArmed = false; // require sensor to clear before next edge

      if (motionKind == MotionKind::STATION) {
        passedCarriers++;
        Serial.print(F("INFO STATION_TRIGGER "));
        Serial.print(passedCarriers);
        Serial.print('/');
        Serial.println(targetCarriers);
        if (passedCarriers >= targetCarriers) {
          completeMotion();
        }
      } else {
        passedCarriers++;
        Serial.print(F("INFO CARRIER "));
        Serial.print(passedCarriers);
        Serial.print('/');
        Serial.println(targetCarriers);
        if (passedCarriers >= targetCarriers) {
          completeMotion();
        }
      }
    }
    prevSensorDetected = true;
  } else {
    edgeArmed = true;
    prevSensorDetected = false;
  }

  // Safety watchdog: stop if no sensor edge arrives within timeout
  if (motionState == MotionState::MOVING && (now - lastSensorEventTime >= safetyTimeoutMs)) {
    motor1.brakeImmediate();
    motionState = MotionState::IDLE;
    motionKind = MotionKind::NONE;
    pendingResultMsg[0] = '\0';
    Serial.println(F("ERROR TIMEOUT"));
  }
}

// ============================================================================
// BUTTONS
// ============================================================================
bool update_debounced_button(uint8_t pin, bool &lastRaw, bool &stableState,
                             unsigned long &lastChangeTime, unsigned long now) {
  bool raw = digitalRead(pin);
  if (raw != lastRaw) {
    lastRaw = raw;
    lastChangeTime = now;
  }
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
      cancelByButton();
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
        if (motionState == MotionState::IDLE) {
          char okCmd[24];
          char doneMsg[24];
          snprintf(okCmd, sizeof(okCmd), "MOVE 1");
          snprintf(doneMsg, sizeof(doneMsg), "DONE MOVE 1");
          beginMotion(MotionKind::MOVE, 1, 1, okCmd, doneMsg);
        }
      }
      moveHeld = false;
    }
  } else if (moveHeld && !moveLongTriggered && (stopStableState != LOW) &&
             (now - moveDownTime >= longPressMs)) {
    moveLongTriggered = true;
    if (motionState == MotionState::IDLE) {
      char okCmd[24];
      char doneMsg[24];
      snprintf(okCmd, sizeof(okCmd), "MOVE %u", (unsigned)fullRotationCarriers);
      snprintf(doneMsg, sizeof(doneMsg), "DONE MOVE %u", (unsigned)fullRotationCarriers);
      beginMotion(MotionKind::MOVE, fullRotationCarriers, 1, okCmd, doneMsg);
    }
  }
}

void applyServoAngles() {
  for (uint8_t i = 0; i < NUM_SERVOS; i++) {
    uint8_t angle = (i == servoStepIndex) ? servoToggleDeg : servoIdleDeg;
    servos[i].write(angle);
  }
}

void cycleServoAngle() {
  servoStepIndex = (servoStepIndex + 1) % (NUM_SERVOS + 1);
  applyServoAngles();
  if (servoStepIndex < NUM_SERVOS) {
    Serial.print(F("INFO SERVO "));
    Serial.print(servoStepIndex + 1);
    Serial.println(F(" ON"));
  } else {
    Serial.println(F("INFO SERVO ALL_OFF"));
  }
}

// ============================================================================
// SERIAL COMMAND INTERFACE
// ============================================================================
void serial_update() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      cmdBuffer[cmdLen] = '\0';
      cmdLen = 0;
      if (cmdBuffer[0] != '\0') {
        processCommand(cmdBuffer);
      }
    } else if (cmdLen < sizeof(cmdBuffer) - 1) {
      cmdBuffer[cmdLen++] = c;
    }
  }
}

bool readLongArg(long minValue, long maxValue, long &value) {
  char *arg = strtok(NULL, " \t");
  if (!arg) {
    Serial.println(F("ERR MISSING_ARG"));
    return false;
  }
  long v = atol(arg);
  if (v < minValue || v > maxValue) {
    Serial.println(F("ERR BAD_RANGE"));
    return false;
  }
  value = v;
  return true;
}

void processCommand(char *line) {
  // Convert to uppercase in place
  for (char *p = line; *p; p++) {
    *p = (char)toupper((unsigned char)*p);
  }

  char *tok = strtok(line, " \t");
  if (!tok) return;

  if (strcmp(tok, "PING") == 0) {
    Serial.println(F("PONG STATION_TEST_4_CONVEYOR_DISPENSER FW=4.0"));
    return;
  }

  if (strcmp(tok, "STATUS") == 0) {
    printStatus();
    return;
  }

  if (strcmp(tok, "?") == 0 || strcmp(tok, "HELP") == 0) {
    printHelp();
    return;
  }

  if (strcmp(tok, "STOP") == 0) {
    handleStopCommand();
    return;
  }

  if (strcmp(tok, "SET_SPEED") == 0) {
    char *arg = strtok(NULL, " \t");
    if (!arg) {
      Serial.println(F("ERR MISSING_ARG"));
      return;
    }
    long v = atol(arg);
    if (v < 1) v = 1;
    if (v > 255) v = 255;
    runSpeedPwm = (uint8_t)v;
    if (motionState == MotionState::MOVING) {
      motor1.setSpeed(runSpeedPwm);
    }
    Serial.print(F("OK SET_SPEED "));
    Serial.println(runSpeedPwm);
    return;
  }

  if (strcmp(tok, "SET_CARRIERS") == 0) {
    char *arg = strtok(NULL, " \t");
    if (!arg) {
      Serial.println(F("ERR MISSING_ARG"));
      return;
    }
    long v = atol(arg);
    if (v < 1) v = 1;
    if (v > 255) v = 255;
    fullRotationCarriers = (uint8_t)v;
    Serial.print(F("OK SET_CARRIERS "));
    Serial.println(fullRotationCarriers);
    return;
  }

  if (strcmp(tok, "SET_ACCEL") == 0) {
    long v;
    if (!readLongArg(1, 255, v)) return;
    accelRate = (uint8_t)v;
    motor1.setAccelRate(accelRate);
    motor2.setAccelRate(accelRate);
    Serial.print(F("OK SET_ACCEL "));
    Serial.println(accelRate);
    return;
  }

  if (strcmp(tok, "SET_DECEL") == 0) {
    long v;
    if (!readLongArg(1, 255, v)) return;
    decelRate = (uint8_t)v;
    motor1.setDecelRate(decelRate);
    motor2.setDecelRate(decelRate);
    Serial.print(F("OK SET_DECEL "));
    Serial.println(decelRate);
    return;
  }

  if (strcmp(tok, "SET_FAST_DECEL") == 0) {
    long v;
    if (!readLongArg(1, 255, v)) return;
    fastDecelRate = (uint8_t)v;
    motor1.setFastDecelRate(fastDecelRate);
    motor2.setFastDecelRate(fastDecelRate);
    Serial.print(F("OK SET_FAST_DECEL "));
    Serial.println(fastDecelRate);
    return;
  }

  if (strcmp(tok, "SET_RAMP_MS") == 0) {
    long v;
    if (!readLongArg(1, 1000, v)) return;
    rampIntervalMs = (unsigned long)v;
    motor1.setRampInterval(rampIntervalMs);
    motor2.setRampInterval(rampIntervalMs);
    Serial.print(F("OK SET_RAMP_MS "));
    Serial.println(rampIntervalMs);
    return;
  }

  if (strcmp(tok, "SET_EDGE_DEBOUNCE") == 0) {
    long v;
    if (!readLongArg(0, 5000, v)) return;
    edgeDebounceMs = (unsigned long)v;
    Serial.print(F("OK SET_EDGE_DEBOUNCE "));
    Serial.println(edgeDebounceMs);
    return;
  }

  if (strcmp(tok, "SET_TIMEOUT") == 0) {
    long v;
    if (!readLongArg(1000, 120000, v)) return;
    safetyTimeoutMs = (unsigned long)v;
    Serial.print(F("OK SET_TIMEOUT "));
    Serial.println(safetyTimeoutMs);
    return;
  }

  if (strcmp(tok, "SET_LONG_PRESS") == 0) {
    long v;
    if (!readLongArg(100, 10000, v)) return;
    longPressMs = (unsigned long)v;
    Serial.print(F("OK SET_LONG_PRESS "));
    Serial.println(longPressMs);
    return;
  }

  if (strcmp(tok, "SET_SERVO_IDLE") == 0) {
    long v;
    if (!readLongArg(0, 180, v)) return;
    servoIdleDeg = (uint8_t)v;
    applyServoAngles();
    Serial.print(F("OK SET_SERVO_IDLE "));
    Serial.println(servoIdleDeg);
    return;
  }

  if (strcmp(tok, "SET_SERVO_TOGGLE") == 0) {
    long v;
    if (!readLongArg(0, 180, v)) return;
    servoToggleDeg = (uint8_t)v;
    applyServoAngles();
    Serial.print(F("OK SET_SERVO_TOGGLE "));
    Serial.println(servoToggleDeg);
    return;
  }

  if (strcmp(tok, "HOME") == 0) {
    if (motionState != MotionState::IDLE) {
      Serial.println(F("ERR BUSY"));
      return;
    }
    beginMotion(MotionKind::HOME, 1, 1, "HOME", "DONE HOME");
    return;
  }

  if (strcmp(tok, "MOVE") == 0) {
    char *arg = strtok(NULL, " \t");
    if (!arg) {
      Serial.println(F("ERR MISSING_ARG"));
      return;
    }
    long n = atol(arg);
    if (n < 1 || n > 255) {
      Serial.println(F("ERR BAD_RANGE"));
      return;
    }
    if (motionState != MotionState::IDLE) {
      Serial.println(F("ERR BUSY"));
      return;
    }
    char okCmd[24];
    char doneMsg[24];
    snprintf(okCmd, sizeof(okCmd), "MOVE %ld", n);
    snprintf(doneMsg, sizeof(doneMsg), "DONE MOVE %ld", n);
    beginMotion(MotionKind::MOVE, (uint8_t)n, 1, okCmd, doneMsg);
    return;
  }

  if (strcmp(tok, "STATION") == 0) {
    char *arg = strtok(NULL, " \t");
    if (!arg) {
      Serial.println(F("ERR MISSING_ARG"));
      return;
    }
    long k = atol(arg);
    if (k < 1 || k > NUM_STATIONS) {
      Serial.println(F("ERR BAD_RANGE"));
      return;
    }
    long count = 1;
    char *argCount = strtok(NULL, " \t");
    bool hasCount = (argCount != NULL);
    if (hasCount) {
      count = atol(argCount);
      if (count < 1 || count > 255) {
        Serial.println(F("ERR BAD_RANGE"));
        return;
      }
    }
    if (motionState != MotionState::IDLE) {
      Serial.println(F("ERR BUSY"));
      return;
    }
    char okCmd[32];
    char doneMsg[32];
    if (hasCount) {
      snprintf(okCmd, sizeof(okCmd), "STATION %ld %ld", k, count);
      snprintf(doneMsg, sizeof(doneMsg), "DONE STATION %ld %ld", k, count);
    } else {
      snprintf(okCmd, sizeof(okCmd), "STATION %ld", k);
      snprintf(doneMsg, sizeof(doneMsg), "DONE STATION %ld", k);
    }
    beginMotion(MotionKind::STATION, (uint8_t)count, (uint8_t)k, okCmd, doneMsg);
    return;
  }

  if (strcmp(tok, "JOG_LEFT") == 0) {
    startJog(true);
    return;
  }

  if (strcmp(tok, "JOG_RIGHT") == 0) {
    startJog(false);
    return;
  }

  if (strcmp(tok, "SERVO") == 0) {
    char *argN = strtok(NULL, " \t");
    char *argA = strtok(NULL, " \t");
    if (!argN || !argA) {
      Serial.println(F("ERR MISSING_ARG"));
      return;
    }
    long n = atol(argN);
    long a = atol(argA);
    if (n < 1 || n > NUM_SERVOS || a < 0 || a > 180) {
      Serial.println(F("ERR BAD_RANGE"));
      return;
    }
    servos[n - 1].write((int)a);
    Serial.print(F("OK SERVO "));
    Serial.print(n);
    Serial.print(' ');
    Serial.println(a);
    return;
  }

  Serial.println(F("ERR UNKNOWN_CMD"));
}

void printStatus() {
  Serial.print(F("STATUS STATE="));
  Serial.print(stateName());
  Serial.print(F(" HOME="));
  Serial.print(homeSensor.isDetected() ? F("DET") : F("---"));
  for (uint8_t i = 0; i < NUM_STATIONS; i++) {
    Serial.print(F(" ST"));
    Serial.print(i + 1);
    Serial.print('=');
    Serial.print(stationSensors[i].isDetected() ? F("DET") : F("---"));
  }
  Serial.print(F(" CARRIERS="));
  Serial.print(fullRotationCarriers);
  Serial.print(F(" SPEED="));
  Serial.print(runSpeedPwm);
  Serial.print(F(" PWM="));
  Serial.print(motor1.getCurrentSpeed());
  Serial.print(F(" TARGET="));
  Serial.print(targetCarriers);
  Serial.print(F(" ACCEL="));
  Serial.print(accelRate);
  Serial.print(F(" DECEL="));
  Serial.print(decelRate);
  Serial.print(F(" FAST_DECEL="));
  Serial.print(fastDecelRate);
  Serial.print(F(" RAMP_MS="));
  Serial.print(rampIntervalMs);
  Serial.print(F(" EDGE_MS="));
  Serial.print(edgeDebounceMs);
  Serial.print(F(" TIMEOUT_MS="));
  Serial.print(safetyTimeoutMs);
  Serial.print(F(" LONG_MS="));
  Serial.print(longPressMs);
  Serial.print(F(" SERVO_IDLE="));
  Serial.print(servoIdleDeg);
  Serial.print(F(" SERVO_TOGGLE="));
  Serial.println(servoToggleDeg);
}

void printHelp() {
  Serial.println(F("HELP PING | STATUS | HOME | MOVE <n> | STATION <1-4> [count] | JOG_LEFT | JOG_RIGHT | STOP"));
  Serial.println(F("HELP SET_SPEED <1-255> | SET_CARRIERS <1-255> | SERVO <1-4> <0-180> | ?"));
  Serial.println(F("HELP SET_ACCEL <1-255> | SET_DECEL <1-255> | SET_FAST_DECEL <1-255> | SET_RAMP_MS <1-1000>"));
  Serial.println(F("HELP SET_EDGE_DEBOUNCE <0-5000> | SET_TIMEOUT <1000-120000> | SET_LONG_PRESS <100-10000>"));
  Serial.println(F("HELP SET_SERVO_IDLE <0-180> | SET_SERVO_TOGGLE <0-180>"));
}
