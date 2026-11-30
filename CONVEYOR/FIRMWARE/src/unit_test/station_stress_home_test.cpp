#include <Arduino.h>
#include <stddef.h>
#include "Blinker.h"
#include "L298NDriver.h"
#include "IBT2Driver.h"
#include "E18Sensor.h"

/*
 * Persistent In-Memory Crash Log (.noinit SRAM)
 * Survives USB/DTR hardware resets as long as the MCU remains powered.
 * Records total runtime and cycles completed before a timeout crash.
 */
static const uint32_t CRASH_LOG_MAGIC = 0x43525348UL; // "CRSH"

struct CrashLog {
  uint32_t magic;            // Signature to distinguish valid SRAM from cold-boot noise
  uint32_t totalRuntimeSec;  // Total runtime before crash (seconds)
  uint32_t cyclesCompleted;  // Completed carrier cycles
  uint16_t stallDurationSec; // Watchdog timeout duration
  uint8_t  valid;            // 1 = crash logged, 0 = clean
  uint32_t checksum;         // Integrity checksum across fields
};

CrashLog lastCrash __attribute__((section(".noinit")));

/* Blinker Heartbeat */
Blinker blink;

/*
 * Motor Pin Mapping:
 * Motor 1 (Station 1): L298N driver on EN 4, IN1 24, IN2 25
 * Motor 4 (Conveyor): IBT-2 driver (BTS7960) with ramp control
 *   Pin 21: r_pwm (Forward PWM)
 *   Pin 20: l_pwm (Reverse PWM)
 *   Pin 19: r_en  (Right Enable)
 *   Pin 18: l_en  (Left Enable)
 */
#define M1_EN    4
#define M1_IN1   24
#define M1_IN2   25

#define M4_R_PWM 21
#define M4_L_PWM 20
#define M4_R_EN  19
#define M4_L_EN  18

L298NDriver motor1(M1_EN, M1_IN1, M1_IN2);
IBT2Driver  motor4(M4_R_PWM, M4_L_PWM, M4_R_EN, M4_L_EN);

/*
 * Photoelectric Sensor Pins (E18 Infrared)
 * Array size: 5 sensors
 *   photo_sensors[0]: Pin 30 (Station 0 / Conveyor Belt Index / Home)
 *   photo_sensors[1]: Pin 31 (Station 1)
 *   photo_sensors[2]: Pin 32 (Station 2)
 *   photo_sensors[3]: Pin 33 (Station 3)
 *   photo_sensors[4]: Pin 34 (Photo 4)
 */
const uint8_t photo_pins[5] = {30, 31, 32, 33, 34};
E18Sensor photo_sensors[5] = {
  E18Sensor(photo_pins[0]),
  E18Sensor(photo_pins[1]),
  E18Sensor(photo_pins[2]),
  E18Sensor(photo_pins[3]),
  E18Sensor(photo_pins[4])
};

// Target sensor for homing / carrier detection: Photo 0 (Pin 30)
#define HOME_SENSOR_INDEX 0

/*
 * Button Pins (Inputs with external pull-ups, active-low)
 *   44: BTN_STEP_DIR_FALSE (Reverse)
 *   45: BTN_HOME (Short = Homing | Long = 16 Carriers)
 *   46: BTN_STOP (Short moving = Stop Conveyor | Short idle = Toggle Motor 1)
 *   47: BTN_STEP_DIR_TRUE (Forward)
 *   47 + 44 Long Press: Stress Test (Continuous cycling)
 */
#define BTN_STEP_DIR_FALSE 44
#define BTN_HOME           45
#define BTN_STOP_STEP      46
#define BTN_STEP_DIR_TRUE  47

// Speed Levels for Motor 4: 25%, 50%, 75%, 100%
const uint8_t SPEED_LEVELS[4]  = {64, 128, 191, 255};
const uint8_t SPEED_PERCENT[4] = {25,  50,  75, 100};

uint8_t m4FwdSpeedIdx = 0; // Starts at 25% (PWM 64)
uint8_t m4RevSpeedIdx = 0; // Starts at 25% (PWM 64)
const uint8_t MAX_SPEED_IDX = 3; // 100% MAX SPEED (PWM 255)

// Timing & Configuration
const unsigned long LONG_PRESS_MS        = 1000;  // 1.0s long press threshold
const uint8_t       TOTAL_CARRIERS       = 16;    // 16 carriers for 1 full rotation
const unsigned long STRESS_TIMEOUT_MS    = 10000; // 10.0s safety timeout if sensor not updated
unsigned long       carrierEdgeFilterMs  = 1000;  // 1.0s window to clear carrier hole
unsigned long       stressPauseDurationMs= 1000;  // 1.0s pause between stress test cycles

// System Operational Modes
enum class MotionMode {
  IDLE,
  MANUAL_FORWARD,
  MANUAL_REVERSE,
  HOMING,          // Move 1 position until home sensor triggered, fast rampdown stop
  ROTATION_16,     // 1 full rotation (16 carriers) at max speed, NO slowdown on 15, fast rampdown on 16
  STRESS_TEST      // Continuous cycling: run at max speed, fast rampdown on sensor, 1s pause, repeat
};

MotionMode motionMode = MotionMode::IDLE;

// Stress Test Sub-state
enum class StressSubState {
  MOVING,
  PAUSED
};
StressSubState stressSubState       = StressSubState::MOVING;
uint32_t       stressCycleCount     = 0;
unsigned long  stressTestStartTime  = 0;
unsigned long  stressPauseStartTime = 0;
unsigned long  stressMoveStartTime  = 0;

// Carrier Tracking State
uint8_t       carrierTargetCount     = 0;
uint8_t       carrierCurrentCount    = 0;
bool          prevHomeSensorDetected = false;
unsigned long lastCarrierDetectTime  = 0;

// Motor 1 (Linear Actuator) State
bool m1IsForward = false;

// Button Timing & Debounce Variables
unsigned long debounce44 = 0;
unsigned long debounce45 = 0;
unsigned long debounce46 = 0;
unsigned long debounce47 = 0;

bool lastReading44 = HIGH;
bool lastReading45 = HIGH;
bool lastReading46 = HIGH;
bool lastReading47 = HIGH;

unsigned long btn44DownTime = 0;
unsigned long btn45DownTime = 0;
unsigned long btn46DownTime = 0;
unsigned long btn47DownTime = 0;

bool btn45Held          = false;
bool btn45LongTriggered = false;

bool btn46Held          = false;
bool btn46LongTriggered = false;

// Dual Button (44 + 47) Long Press for Stress Test
bool dualHeld          = false;
bool dualLongTriggered = false;
unsigned long dualDownTime = 0;

// Function Declarations
void button_update();
void motion_update();
void serial_update();
void print_sensor_status();
void print_help();
void print_formatted_time(unsigned long ms);
void print_crash_log();
void reset_crash_log();
void clear_crash_log_data();
void init_crash_log_sram();
uint32_t compute_crash_log_checksum(const CrashLog& log);
void print_eq_line();
void print_dash_line();
void print_stress_stopped_summary();
void print_speed_value(uint8_t idx);
void toggle_motor1();
bool isConveyorMoving();

// Motion API
void start_homing();
void start_rotation_16_carrier();
void start_stress_test();
void stop_all_conveyor();

void setup() {
  blink.begin();
  Serial.begin(115200);

  // Initialize Motor 1 (L298N linear actuator)
  motor1.begin();
  motor1.setSpeed(255);

  // Initialize Motor 4 (IBT-2 conveyor driver)
  motor4.begin();
  // Configure smooth launch (~250ms) to eliminate stall inrush spikes,
  // and very fast rampdown (~70ms) on stop/brake to eliminate back-EMF spikes
  motor4.setRampRates(10.0f, 15.0f, 35.0f);
  motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
  motor4.stopImmediate();

  // Initialize all photo sensors
  for (int i = 0; i < 5; i++) {
    photo_sensors[i].begin();
  }
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  // Configure button inputs
  pinMode(BTN_STEP_DIR_TRUE, INPUT);
  pinMode(BTN_HOME, INPUT);
  pinMode(BTN_STOP_STEP, INPUT);
  pinMode(BTN_STEP_DIR_FALSE, INPUT);

  print_eq_line();
  Serial.println(F("=== STATION CONVEYOR CONTROLLER (HOME + 16 ROTATION + STRESS) ==="));
  print_eq_line();
  Serial.println(F("Hardware: Motor 1 = L298N | Motor 4 = IBT-2 (Pins: 21 RPWM, 20 LPWM, 19 R_EN, 18 L_EN)"));
  Serial.println(F("--- BUTTON & TERMINAL CONTROLS ---"));
  Serial.println(F("  BTN_HOME (Pin 45)      : Short Press = HOMING"));
  Serial.println(F("                           Long Press (1s) = 1 FULL ROTATION (16 Carriers, No Slowdown)"));
  Serial.println(F("  BTN_FORWARD (Pin 47)   : Short Press = FORWARD (25% -> 50% -> 75% -> 100%)"));
  Serial.println(F("  BTN_REVERSE (Pin 44)   : Short Press = REVERSE (25% -> 50% -> 75% -> 100%)"));
  Serial.println(F("  BTN_STOP (Pin 46)      : Short Press (Moving) = STOP CONVEYOR"));
  Serial.println(F("                           Short Press (Idle)   = TOGGLE MOTOR 1 UP/DOWN"));
  Serial.println(F("                           Long Press (Idle 1s) = SHOW CRASH LOG IN TERMINAL"));
  Serial.println(F("  BTN 47 + BTN 44        : Long Press Both (1s) = START/STOP STRESS TEST"));
  Serial.println(F("                           (Safety: Auto-stop if sensor not updated > 10s)"));
  Serial.println(F("  Serial Command 'L'     : Show Crash Log (Total runtime before crash)"));
  Serial.println(F("  Serial Command 'C'     : Reset / Clear Crash Report"));
  print_dash_line();
  Serial.print(F("Target Sensor: Photo ["));
  Serial.print(HOME_SENSOR_INDEX);
  Serial.print(F("] on Pin "));
  Serial.print(photo_pins[HOME_SENSOR_INDEX]);
  Serial.print(F(" | Manual Speed: PWM "));
  Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
  Serial.print(F(" ("));
  Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
  Serial.print(F("%) | Auto Speed: PWM "));
  Serial.print(SPEED_LEVELS[MAX_SPEED_IDX]);
  Serial.println(F(" (100% MAX)"));
  print_eq_line();

  // Validate .noinit SRAM crash log (preserves crash data across USB/DTR resets)
  init_crash_log_sram();
  if (lastCrash.valid == 1) {
    Serial.println(F(">>> [SRAM LOG PRESERVED] Unread crash log recovered after reset:"));
    print_crash_log();
  }
}

void loop() {
  blink.update();
  motor4.update(); // Non-blocking ramp and PWM generator for IBT-2
  button_update();
  motion_update();
  serial_update();
}

// ============================================================================
// BUTTON CONTROLLER
// ============================================================================
void button_update() {
  unsigned long now = millis();

  bool r44 = digitalRead(BTN_STEP_DIR_FALSE);
  bool r45 = digitalRead(BTN_HOME);
  bool r46 = digitalRead(BTN_STOP_STEP);
  bool r47 = digitalRead(BTN_STEP_DIR_TRUE);

  // --- DUAL BUTTON (47 + 44) DETECTION FOR STRESS TEST ---
  if (r44 == LOW && r47 == LOW) {
    if (!dualHeld) {
      dualHeld = true;
      dualDownTime = now;
      dualLongTriggered = false;
    } else if (!dualLongTriggered && (now - dualDownTime >= LONG_PRESS_MS)) {
      dualLongTriggered = true;
      // Toggle Continuous Stress Test!
      if (motionMode == MotionMode::STRESS_TEST) {
        Serial.println(F(">>> Buttons (47 + 44): Long press -> STOPPING Stress Test..."));
        print_stress_stopped_summary();
        stop_all_conveyor();
      } else {
        Serial.println(F(">>> Buttons (47 + 44): Long press -> STARTING STRESS TEST at MAX SPEED!"));
        start_stress_test();
      }
    }
  } else if (r44 == HIGH && r47 == HIGH) {
    dualHeld = false;
    dualLongTriggered = false;
  }

  // --- BUTTON 45: SHORT = HOMING | LONG = 16 CARRIER ROTATION ---
  if (r45 != lastReading45 && (now - debounce45 > 50)) {
    debounce45 = now;
    lastReading45 = r45;

    if (r45 == LOW) {
      // Pressed down
      btn45Held = true;
      btn45DownTime = now;
      btn45LongTriggered = false;
    } else {
      // Released
      if (btn45Held && !btn45LongTriggered) {
        // Short press detected: HOMING
        if (motionMode == MotionMode::STRESS_TEST) {
          Serial.println(F("Button (45): Short press during Stress Test -> Stopping Test"));
          print_stress_stopped_summary();
          stop_all_conveyor();
        } else {
          Serial.println(F("Button (45): Short press -> Starting HOMING..."));
          start_homing();
        }
      }
      btn45Held = false;
    }
  } else if (btn45Held && !btn45LongTriggered) {
    if (now - btn45DownTime >= LONG_PRESS_MS) {
      btn45LongTriggered = true;
      // Long press detected: 1 FULL ROTATION (16 CARRIERS)
      Serial.println(F("Button (45): Long press (1s) -> Starting 1 FULL ROTATION (16 Carriers) at MAX SPEED!"));
      start_rotation_16_carrier();
    }
  }

  // --- BUTTON 47: FORWARD SPEED CYCLE (25% -> 50% -> 75% -> 100%) ---
  if (r47 != lastReading47 && (now - debounce47 > 50)) {
    debounce47 = now;
    lastReading47 = r47;

    if (r47 == LOW) {
      btn47DownTime = now;
    } else {
      // Released
      if (!dualLongTriggered && (r44 == HIGH) && (now - btn47DownTime < LONG_PRESS_MS)) {
        if (motionMode == MotionMode::STRESS_TEST || motionMode == MotionMode::HOMING || motionMode == MotionMode::ROTATION_16) {
          // If in automated mode, button 47 cycles speed on the fly
          m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
          motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
          motor4.move();

          Serial.print(F("Button (47): Auto Run Speed set to: "));
          print_speed_value(m4FwdSpeedIdx);
        } else {
          // Manual continuous FORWARD move
          if (motionMode == MotionMode::MANUAL_FORWARD) {
            m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
          } else {
            // Stopped or in reverse: Start forward at 25% speed (PWM 64)
            m4FwdSpeedIdx = 0;
            motionMode = MotionMode::MANUAL_FORWARD;
          }

          motor4.setDir(0);
          motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
          motor4.move();

          Serial.print(F("Button (47): Motor 4 FORWARD Speed: "));
          print_speed_value(m4FwdSpeedIdx);
        }
      }
    }
  }

  // --- BUTTON 44: REVERSE SPEED CYCLE (25% -> 50% -> 75% -> 100%) ---
  if (r44 != lastReading44 && (now - debounce44 > 50)) {
    debounce44 = now;
    lastReading44 = r44;

    if (r44 == LOW) {
      btn44DownTime = now;
    } else {
      // Released
      if (!dualLongTriggered && (r47 == HIGH) && (now - btn44DownTime < LONG_PRESS_MS)) {
        if (motionMode == MotionMode::STRESS_TEST || motionMode == MotionMode::HOMING || motionMode == MotionMode::ROTATION_16) {
          Serial.println(F("Button (44): Automated motion active -> Stopping conveyor"));
          stop_all_conveyor();
        }

        if (motionMode == MotionMode::MANUAL_REVERSE) {
          m4RevSpeedIdx = (m4RevSpeedIdx + 1) % 4;
        } else {
          // Stopped or in forward: Start reverse at 25% speed (PWM 64)
          m4RevSpeedIdx = 0;
          motionMode = MotionMode::MANUAL_REVERSE;
        }

        motor4.setDir(1);
        motor4.setSpeed(SPEED_LEVELS[m4RevSpeedIdx]);
        motor4.move();

        Serial.print(F("Button (44): Motor 4 REVERSE Speed: "));
        print_speed_value(m4RevSpeedIdx);
      }
    }
  }

  // --- BUTTON 46: STOP CONVEYOR (Moving) OR TOGGLE MOTOR 1 (Short idle) OR SHOW CRASH LOG (Long idle) ---
  if (r46 != lastReading46 && (now - debounce46 > 50)) {
    debounce46 = now;
    lastReading46 = r46;

    if (r46 == LOW) {
      btn46Held = true;
      btn46DownTime = now;
      btn46LongTriggered = false;
    } else {
      // Released
      if (isConveyorMoving()) {
        if (motionMode == MotionMode::STRESS_TEST) {
          print_stress_stopped_summary();
        }
        Serial.println(F("Button (46): Conveyor active -> STOPPING (Fast Ramp-Down + Active Dynamic Brake)"));
        stop_all_conveyor();
      } else if (btn46Held && !btn46LongTriggered) {
        Serial.print(F("Button (46): Conveyor idle -> Toggle "));
        toggle_motor1();
      }
      btn46Held = false;
    }
  } else if (btn46Held && !btn46LongTriggered) {
    if (!isConveyorMoving() && (now - btn46DownTime >= LONG_PRESS_MS)) {
      btn46LongTriggered = true;
      Serial.println(F("Button (46): Long press (1s) detected -> Displaying Last Crash Log:"));
      print_crash_log();
    }
  }
}

// ============================================================================
// MOTION CONTROLLERS: HOMING, 16 CARRIER ROTATION & STRESS TEST
// ============================================================================

// 1. Start Homing (move forward until home sensor triggered)
void start_homing() {
  motionMode = MotionMode::HOMING;
  carrierTargetCount = 1;
  carrierCurrentCount = 0;

  lastCarrierDetectTime = millis();
  stressMoveStartTime = millis();
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  motor4.setDir(0);
  motor4.setSpeed(SPEED_LEVELS[MAX_SPEED_IDX]); // Smooth ramp launch to max speed
  motor4.move();

  print_eq_line();
  Serial.print(F(">>> [HOMING STARTED] Speed: PWM "));
  Serial.print(SPEED_LEVELS[MAX_SPEED_IDX]);
  Serial.println(F(" (100% MAX SPEED), moving until Home Sensor detected..."));
  print_eq_line();
}

// 2. Start 1 Full Rotation (16 carriers, full speed, NO slowdown at 15, fast rampdown on 16)
void start_rotation_16_carrier() {
  motionMode = MotionMode::ROTATION_16;
  carrierTargetCount = TOTAL_CARRIERS; // 16 carriers
  carrierCurrentCount = 0;

  lastCarrierDetectTime = millis();
  stressMoveStartTime = millis();
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  motor4.setDir(0);
  motor4.setSpeed(SPEED_LEVELS[MAX_SPEED_IDX]); // 100% MAX SPEED
  motor4.move();

  print_eq_line();
  Serial.print(F(">>> [1 FULL ROTATION (16 CARRIERS) STARTED] Speed: PWM "));
  Serial.print(SPEED_LEVELS[MAX_SPEED_IDX]);
  Serial.println(F(" (100% MAX SPEED) | Fast Ramp-Down Brake on Carrier 16"));
  print_eq_line();
}

// 3. Start Continuous Stress Test
void start_stress_test() {
  motionMode = MotionMode::STRESS_TEST;
  stressSubState = StressSubState::MOVING;
  stressCycleCount = 0;
  stressTestStartTime = millis();

  // Reset any previous crash report when a new stress test begins
  clear_crash_log_data();

  lastCarrierDetectTime = millis();
  stressMoveStartTime = millis();
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  motor4.setDir(0);
  motor4.setSpeed(SPEED_LEVELS[MAX_SPEED_IDX]); // 100% MAX SPEED
  motor4.move();

  print_eq_line();
  Serial.print(F(">>> [STRESS TEST STARTED] Speed: PWM "));
  Serial.print(SPEED_LEVELS[MAX_SPEED_IDX]);
  Serial.println(F(" (100% MAX SPEED) | Smooth Launch + Fast Ramp-Down Brake | 1s Pause"));
  Serial.println(F(">>> Safety: 10s sensor watchdog active (halts if sensor not updated)"));
  Serial.println(F(">>> Runtime counter initialized: 0h 0m 0s"));
  print_eq_line();
}

// 4. Stop Conveyor Safely
void stop_all_conveyor() {
  motor4.brake(true); // Very fast rampdown to 0, then locks low-side dynamic brake
  motionMode = MotionMode::IDLE;
  carrierCurrentCount = 0;
  carrierTargetCount = 0;

  Serial.println(F(">>> [CONVEYOR STOPPED] Fast ramp-down applied -> Active dynamic brake locked."));
}

// Unified Motion Update Loop
void motion_update() {
  bool currentDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();
  bool sensorTriggered = (!prevHomeSensorDetected && currentDetected);

  // --- A. HOMING HANDLER ---
  if (motionMode == MotionMode::HOMING) {
    if (sensorTriggered) {
      if (millis() - lastCarrierDetectTime >= carrierEdgeFilterMs) {
        // Sensor found: Very fast rampdown to stop
        motor4.brake(true);
        motionMode = MotionMode::IDLE;

        unsigned long transitTime = millis() - stressMoveStartTime;
        print_eq_line();
        Serial.print(F(">>> [HOMING COMPLETE] Home sensor reached in "));
        Serial.print(transitTime);
        Serial.println(F(" ms."));
        Serial.println(F(">>> FAST RAMP-DOWN + ACTIVE DYNAMIC BRAKE LOCKED! Halted at Home."));
        print_eq_line();
      } else {
        Serial.print(F("[Filter] Ignored startup edge inside blanking window ("));
        Serial.print(millis() - lastCarrierDetectTime);
        Serial.println(F(" ms)"));
      }
    }
  }

  // --- B. 1 FULL ROTATION (16 CARRIERS) HANDLER ---
  // Note: Does NOT slow down at carrier 15; maintains full speed, then fast rampdowns on carrier 16
  else if (motionMode == MotionMode::ROTATION_16) {
    if (sensorTriggered) {
      if (millis() - lastCarrierDetectTime >= carrierEdgeFilterMs) {
        carrierCurrentCount++;
        lastCarrierDetectTime = millis();

        Serial.print(F(">>> [ROTATION 16] Carrier #"));
        Serial.print(carrierCurrentCount);
        Serial.print(F(" / "));
        Serial.print(TOTAL_CARRIERS);
        Serial.println(F(" passed."));

        if (carrierCurrentCount >= TOTAL_CARRIERS) {
          // Reached carrier 16: Do very fast rampdown to stop!
          motor4.brake(true);
          motionMode = MotionMode::IDLE;

          unsigned long transitTime = millis() - stressMoveStartTime;
          print_eq_line();
          Serial.print(F(">>> [1 FULL ROTATION COMPLETE] 16 Carriers completed in "));
          Serial.print(transitTime);
          Serial.println(F(" ms."));
          Serial.println(F(">>> FAST RAMP-DOWN + ACTIVE DYNAMIC BRAKE LOCKED! Conveyor halted."));
          print_eq_line();
        }
      } else {
        Serial.print(F("[Filter] Ignored edge inside blanking window ("));
        Serial.print(millis() - lastCarrierDetectTime);
        Serial.println(F(" ms)"));
      }
    }
  }

  // --- C. CONTINUOUS STRESS TEST HANDLER ---
  else if (motionMode == MotionMode::STRESS_TEST) {
    if (stressSubState == StressSubState::MOVING) {
      // 10-second watchdog: if sensor is not updated/detected for longer than 10s, abort stress test
      if (millis() - stressMoveStartTime >= STRESS_TIMEOUT_MS) {
        unsigned long crashDuration = millis() - stressTestStartTime;
        stop_all_conveyor();

        // Save crash log in persistent (.noinit) SRAM
        lastCrash.magic = CRASH_LOG_MAGIC;
        lastCrash.totalRuntimeSec = (uint32_t)(crashDuration / 1000);
        lastCrash.cyclesCompleted = stressCycleCount;
        lastCrash.stallDurationSec = (uint16_t)((millis() - stressMoveStartTime) / 1000);
        lastCrash.valid = 1;
        lastCrash.checksum = compute_crash_log_checksum(lastCrash);

        print_crash_log();
        return;
      }

      if (sensorTriggered) {
        if (millis() - lastCarrierDetectTime >= carrierEdgeFilterMs) {
          // Hit sensor: Very fast rampdown to stop
          motor4.brake(true);

          stressCycleCount++;
          stressPauseStartTime = millis();
          stressSubState = StressSubState::PAUSED;
          lastCarrierDetectTime = millis();

          unsigned long transitTime = millis() - stressMoveStartTime;
          unsigned long currentRuntime = millis() - stressTestStartTime;
          print_dash_line();
          Serial.print(F(">>> [STRESS TEST] Cycle #"));
          Serial.print(stressCycleCount);
          Serial.print(F(" reached station in "));
          Serial.print(transitTime);
          Serial.println(F(" ms."));
          Serial.print(F(">>> Runtime: "));
          print_formatted_time(currentRuntime);
          Serial.print(F(" | Completed Cycles: "));
          Serial.println(stressCycleCount);
          Serial.print(F(">>> FAST RAMP-DOWN + ACTIVE DYNAMIC BRAKE HIT! Pausing for "));
          Serial.print(stressPauseDurationMs);
          Serial.println(F(" ms..."));
          print_dash_line();
        }
      }
    } else if (stressSubState == StressSubState::PAUSED) {
      // Station pause delay elapsed: Launch next cycle forward at max speed
      if (millis() - stressPauseStartTime >= stressPauseDurationMs) {
        Serial.print(F(">>> [STRESS TEST] Pause complete. Launching Cycle #"));
        Serial.print(stressCycleCount + 1);
        Serial.println(F(" with smooth ramp launch at 100% MAX SPEED..."));

        lastCarrierDetectTime = millis();
        stressMoveStartTime = millis();
        stressSubState = StressSubState::MOVING;

        motor4.setDir(0);
        motor4.setSpeed(SPEED_LEVELS[MAX_SPEED_IDX]);
        motor4.move();
      }
    }
  }

  prevHomeSensorDetected = currentDetected;
}

// Check if conveyor is actively running or ramping
bool isConveyorMoving() {
  return (motionMode != MotionMode::IDLE) || motor4.isRunning() || motor4.isRamping();
}

// Toggle Motor 1 (Linear Actuator) Forward/Up vs Backward/Down
void toggle_motor1() {
  if (m1IsForward) {
    Serial.println(F("Motor 1 -> BACKWARD / DOWN"));
    motor1.setDir(0);
    motor1.move();
    m1IsForward = false;
  } else {
    Serial.println(F("Motor 1 -> FORWARD / UP"));
    motor1.setDir(1);
    motor1.move();
    m1IsForward = true;
  }
}

// Print Sensor Readings & System Status
void print_sensor_status() {
  Serial.print(F("Sensors: ["));
  for (int i = 0; i < 5; i++) {
    Serial.print(F("P"));
    Serial.print(i);
    Serial.print(F(":"));
    Serial.print(photo_sensors[i].isDetected() ? F("DET") : F("---"));
    if (i < 4) Serial.print(F(" | "));
  }
  Serial.print(F("] | Mode: "));
  switch (motionMode) {
    case MotionMode::IDLE:           Serial.print(F("IDLE")); break;
    case MotionMode::MANUAL_FORWARD: Serial.print(F("MANUAL_FORWARD")); break;
    case MotionMode::MANUAL_REVERSE: Serial.print(F("MANUAL_REVERSE")); break;
    case MotionMode::HOMING:         Serial.print(F("HOMING")); break;
    case MotionMode::ROTATION_16:    Serial.print(F("ROTATION_16")); break;
    case MotionMode::STRESS_TEST:
      Serial.print(F("STRESS_TEST ("));
      Serial.print(stressSubState == StressSubState::MOVING ? F("MOVING") : F("PAUSED"));
      Serial.print(F(") | Runtime: "));
      print_formatted_time(millis() - stressTestStartTime);
      if (stressSubState == StressSubState::MOVING) {
        Serial.print(F(" [Watchdog: "));
        Serial.print((millis() - stressMoveStartTime) / 1000.0f, 1);
        Serial.print(F("s/10s]"));
      }
      break;
  }
  Serial.print(F(" | Motor4 PWM: "));
  Serial.print(motor4.getCurrentSpeed());
  Serial.print(F("/"));
  Serial.print(motor4.getTargetSpeed());
  Serial.print(F(" | Stress Cycles: "));
  Serial.println(stressCycleCount);

  if (lastCrash.valid == 1) {
    Serial.print(F("Last Crash Log: Total Runtime = "));
    print_formatted_time((unsigned long)lastCrash.totalRuntimeSec * 1000UL);
    Serial.print(F(" | Cycles Completed = "));
    Serial.print(lastCrash.cyclesCompleted);
    Serial.println(F(" (Press 'L' for full report)"));
  }
}

void print_help() {
  Serial.println(F("--- Serial Commands Menu ---"));
  Serial.println(F(" 'H' / 'h' : Start HOMING (Move to next home sensor)"));
  Serial.println(F(" 'R' / 'r' : 1 FULL ROTATION (16 Carriers at MAX speed, no slowdown at 15)"));
  Serial.println(F(" 'X' / 'x' : Start / Stop Continuous STRESS TEST"));
  Serial.println(F(" 'L' / 'l' : Show LAST CRASH LOG (Total time & cycles before crash)"));
  Serial.println(F(" 'C' / 'c' : Reset / Clear Crash Report"));
  Serial.println(F(" 'F' / 'f' : Conveyor FORWARD (Starts at 25% -> cycles 50% -> 75% -> 100%)"));
  Serial.println(F(" 'B' / 'b' : Conveyor REVERSE (Starts at 25% -> cycles 50% -> 75% -> 100%)"));
  Serial.println(F(" 'S' / 's' : STOP Conveyor (Fast Ramp-Down + Dynamic Brake)"));
  Serial.println(F(" 'K' / 'k' : Direct Dynamic Brake"));
  Serial.println(F(" '!'       : EMERGENCY IMMEDIATE BRAKE (No ramp)"));
  Serial.println(F(" 'T' / 't' : Toggle Motor 1 (Linear Actuator UP/DOWN)"));
  Serial.println(F(" '+' / '-' : Increase / Decrease Manual Forward Speed"));
  Serial.println(F(" '<' / '>' : Adjust Station Pause Duration (-250ms / +250ms)"));
  Serial.println(F(" '[' / ']' : Adjust Carrier Edge Blanking Filter (-50ms / +50ms)"));
  Serial.println(F(" 'P' / 'p' : Read all Photoelectric Sensors & System Status"));
  Serial.println(F(" '?'       : Print this Help Menu"));
}

// Serial Monitor Control
void serial_update() {
  if (Serial.available() > 0) {
    char c = Serial.read();

    if (c == 'H' || c == 'h') {
      if (motionMode == MotionMode::STRESS_TEST) stop_all_conveyor();
      start_homing();
    } else if (c == 'R' || c == 'r') {
      if (motionMode == MotionMode::STRESS_TEST) stop_all_conveyor();
      start_rotation_16_carrier();
    } else if (c == 'X' || c == 'x') {
      if (motionMode == MotionMode::STRESS_TEST) {
        Serial.println(F("Serial: Stopping Stress Test..."));
        print_stress_stopped_summary();
        stop_all_conveyor();
      } else {
        Serial.println(F("Serial: Starting Stress Test at MAX SPEED!"));
        start_stress_test();
      }
    } else if (c == 'S' || c == 's') {
      if (motionMode == MotionMode::STRESS_TEST) {
        print_stress_stopped_summary();
      }
      Serial.println(F("Serial: STOP requested."));
      stop_all_conveyor();
    } else if (c == 'K' || c == 'k') {
      Serial.println(F("Serial: Engaging Fast Ramp-Down + Dynamic Brake."));
      motor4.brake(true);
      motionMode = MotionMode::IDLE;
    } else if (c == '!') {
      Serial.println(F("Serial: EMERGENCY IMMEDIATE BRAKE (no ramp)!"));
      motor4.brakeImmediate();
      motionMode = MotionMode::IDLE;
    } else if (c == 'F' || c == 'f') {
      if (motionMode == MotionMode::STRESS_TEST || motionMode == MotionMode::HOMING || motionMode == MotionMode::ROTATION_16) {
        stop_all_conveyor();
      }
      if (motionMode == MotionMode::MANUAL_FORWARD) {
        m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      } else {
        m4FwdSpeedIdx = 0; // Starts at 25% (PWM 64)
        motionMode = MotionMode::MANUAL_FORWARD;
      }
      motor4.setDir(0);
      motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      motor4.move();

      Serial.print(F("Serial: Conveyor FORWARD Speed: "));
      print_speed_value(m4FwdSpeedIdx);
    } else if (c == 'B' || c == 'b') {
      if (motionMode == MotionMode::STRESS_TEST || motionMode == MotionMode::HOMING || motionMode == MotionMode::ROTATION_16) {
        stop_all_conveyor();
      }
      if (motionMode == MotionMode::MANUAL_REVERSE) {
        m4RevSpeedIdx = (m4RevSpeedIdx + 1) % 4;
      } else {
        m4RevSpeedIdx = 0; // Starts at 25% (PWM 64)
        motionMode = MotionMode::MANUAL_REVERSE;
      }
      motor4.setDir(1);
      motor4.setSpeed(SPEED_LEVELS[m4RevSpeedIdx]);
      motor4.move();

      Serial.print(F("Serial: Conveyor REVERSE Speed: "));
      print_speed_value(m4RevSpeedIdx);
    } else if (c == 'T' || c == 't') {
      Serial.print(F("Serial: Toggle "));
      toggle_motor1();
    } else if (c == '+' || c == '=') {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.print(F("Forward Speed set to: "));
      print_speed_value(m4FwdSpeedIdx);
    } else if (c == '-' || c == '_') {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 3) % 4;
      motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.print(F("Forward Speed set to: "));
      print_speed_value(m4FwdSpeedIdx);
    } else if (c == '>' || c == '.') {
      stressPauseDurationMs += 250;
      Serial.print(F("Station Pause Delay set to: "));
      Serial.print(stressPauseDurationMs);
      Serial.println(F(" ms"));
    } else if (c == '<' || c == ',') {
      if (stressPauseDurationMs >= 250) stressPauseDurationMs -= 250;
      Serial.print(F("Station Pause Delay set to: "));
      Serial.print(stressPauseDurationMs);
      Serial.println(F(" ms"));
    } else if (c == ']' || c == '}') {
      carrierEdgeFilterMs += 50;
      Serial.print(F("Carrier Edge Filter Window set to: "));
      Serial.print(carrierEdgeFilterMs);
      Serial.println(F(" ms"));
    } else if (c == '[' || c == '{') {
      if (carrierEdgeFilterMs >= 100) carrierEdgeFilterMs -= 50;
      Serial.print(F("Carrier Edge Filter Window set to: "));
      Serial.print(carrierEdgeFilterMs);
      Serial.println(F(" ms"));
    } else if (c == 'P' || c == 'p') {
      print_sensor_status();
    } else if (c == 'L' || c == 'l') {
      print_crash_log();
    } else if (c == 'C' || c == 'c') {
      reset_crash_log();
    } else if (c == '?') {
      print_help();
    }
  }
}

void print_eq_line() {
  Serial.println(F("=================================================================="));
}

void print_dash_line() {
  Serial.println(F("------------------------------------------------------------------"));
}

void print_stress_stopped_summary() {
  Serial.print(F(">>> Stress Test Stopped. Total Runtime: "));
  print_formatted_time(millis() - stressTestStartTime);
  Serial.print(F(" | Cycles Completed: "));
  Serial.println(stressCycleCount);
}

void print_speed_value(uint8_t idx) {
  Serial.print(SPEED_PERCENT[idx]);
  Serial.print(F("% (PWM: "));
  Serial.print(SPEED_LEVELS[idx]);
  Serial.println(F(")"));
}

// Compute FNV-1a checksum across CrashLog fields (excluding checksum itself)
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

// Clear CrashLog fields while keeping valid .noinit magic & checksum
void clear_crash_log_data() {
  lastCrash.magic = CRASH_LOG_MAGIC;
  lastCrash.totalRuntimeSec = 0;
  lastCrash.cyclesCompleted = 0;
  lastCrash.stallDurationSec = 0;
  lastCrash.valid = 0;
  lastCrash.checksum = compute_crash_log_checksum(lastCrash);
}

// Validate .noinit SRAM crash log; zero it only on cold power-on / corruption
void init_crash_log_sram() {
  if (lastCrash.magic != CRASH_LOG_MAGIC ||
      lastCrash.checksum != compute_crash_log_checksum(lastCrash) ||
      lastCrash.valid > 1) {
    clear_crash_log_data();
  }
}

// Reset / Clear the crash report
void reset_crash_log() {
  clear_crash_log_data();
  Serial.println(F(">>> Crash report RESET / CLEARED (system clean)."));
}

// Format duration in hours, minutes, and seconds
void print_formatted_time(unsigned long ms) {
  unsigned long totalSec = ms / 1000;
  unsigned long hours = totalSec / 3600;
  unsigned long minutes = (totalSec % 3600) / 60;
  unsigned long seconds = totalSec % 60;

  if (hours > 0) {
    Serial.print(hours);
    Serial.print(F(" hr "));
  }
  Serial.print(minutes);
  Serial.print(F(" min "));
  Serial.print(seconds);
  Serial.print(F(" sec"));
}

// Display full Crash Log from RAM
void print_crash_log() {
  Serial.println();
  print_eq_line();
  Serial.println(F("===================== [LAST CRASH REPORT LOG] ===================="));
  print_eq_line();
  if (lastCrash.valid == 1) {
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
    Serial.println(F(" seconds without sensor trigger"));
    Serial.println(F(">>> REASON                    : E18 Home Sensor failed to update within 10s"));
  } else {
    Serial.println(F(">>> No crash recorded in memory (system clean)."));
  }
  print_eq_line();
  Serial.println();
}
