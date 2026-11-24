#include <Arduino.h>
#include "Blinker.h"
#include "L298NDriver.h"
#include "IBT2Driver.h"
#include "E18Sensor.h"

/* Blinker Heartbeat */
Blinker blink;

/*
 * Motor Pin Mapping:
 * Motor 1 (Station 1): L298N driver on EN 4, IN1 24, IN2 25
 * Motor 4 (Conveyor): IBT-2 driver (BTS7960 high-current H-bridge) with ramp control
 *   Pin 21: r_pwm (Right PWM / Forward PWM)
 *   Pin 20: l_pwm (Left PWM / Reverse PWM)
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
 * Photoelectric Sensor Pins (E18 Infrared - as in station_test.cpp & station_test_home.cpp)
 * Array size: 5 sensors
 *   photo_sensors[0]: Pin 30 (Station 0 / Conveyor Belt Index / Home)
 *   photo_sensors[1]: Pin 31 (Station 1)
 *   photo_sensors[2]: Pin 32 (Station 2)
 *   photo_sensors[3]: Pin 33 (Station 3)
 *   photo_sensors[4]: Pin 34 (Photo 4)
 */
uint8_t photo_pins[5] = {30, 31, 32, 33, 34};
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
 * Button Pins (44: Reverse, 45: Stress Test / Move, 46: Stop / Toggle M1, 47: Forward)
 */
#define BTN_STEP_DIR_FALSE 44 // Button 44: Motor 4 Reverse (speed cycle)
#define BTN_HOME           45 // Button 45: Short = Move 1 Carrier | Long (1s) = Continuous Stress Test
#define BTN_STOP_STEP      46 // Button 46: Stop conveyor / Cancel test | Toggle Motor 1 if idle
#define BTN_STEP_DIR_TRUE  47 // Button 47: Motor 4 Forward (speed cycle)

// Debounce state tracking
bool lastBtn44 = HIGH;
bool lastBtn45 = HIGH;
bool lastBtn46 = HIGH;
bool lastBtn47 = HIGH;

unsigned long debounce44 = 0;
unsigned long debounce45 = 0;
unsigned long debounce46 = 0;
unsigned long debounce47 = 0;

// Speed cycle for Motor 4: 25%, 50%, 75%, 100%
const uint8_t SPEED_LEVELS[4]  = {64, 128, 191, 255};
const uint8_t SPEED_PERCENT[4] = {25,  50,  75, 100};

// Manual Move Buttons (44: Reverse, 47: Forward) start at 25% speed (index 0)
uint8_t m4FwdSpeedIdx = 0; // Starts at 25% (PWM 64)
uint8_t m4RevSpeedIdx = 0; // Starts at 25% (PWM 64)

// Only Stress Test / Move Button (45) runs at 100% MAX SPEED (index 3)
const uint8_t STRESS_TEST_SPEED_IDX = 3; // 100% MAX SPEED (PWM 255)

// Long Press & Sensor Blanking Settings
const unsigned long LONG_PRESS_MS     = 1000; // Hold Button 45 for >= 1s to toggle Stress Test
unsigned long carrierEdgeFilterMs     = 1000; // Blanking window to clear current carrier & hole
unsigned long stressPauseDurationMs   = 1000; // Delay pause at home station between cycles (1 sec)

enum class Motor4State {
  STOPPED,
  FORWARD,
  REVERSE
};

Motor4State m4State = Motor4State::STOPPED;

// Stress Test State Machine
enum class StressState {
  IDLE,    // Inactive
  MOVING,  // Conveyor running towards next station trigger
  PAUSED   // Hit sensor, fast ramped dynamic brake active, pausing for stressPauseDurationMs
};

StressState   stressState            = StressState::IDLE;
bool          stressTestActive       = false;
uint32_t      stressCycleCount       = 0;
unsigned long stressPauseStartTime   = 0;
unsigned long stressMoveStartTime    = 0;

// Single Carrier Move State
bool          singleMoveActive       = false;
unsigned long lastCarrierDetectTime  = 0;
bool          prevHomeSensorDetected = false;

// Button 45 Long Press tracking
unsigned long btnHomePressTime          = 0;
bool          btnHomeIsHeld             = false;
bool          btnHomeLongPressTriggered = false;

// Motor 1 (Linear Actuator) State
bool m1IsForward = false;

// Function declarations
bool checkButton(uint8_t pin, bool &lastState, unsigned long &lastTime);
void button_update();
void stress_test_update();
void serial_update();
void print_sensor_status();
void print_help();
void toggle_motor1();
bool isConveyorMoving();

// Stress Test & Motion API
void start_stress_test();
void stop_all_conveyor();
void start_single_carrier_move();

void setup() {
  blink.begin();
  Serial.begin(115200);

  // Initialize motors
  motor1.begin();
  motor1.setSpeed(255);

  motor4.begin();
  // Configure smooth ramp-up (~250ms) to eliminate stall inrush current spikes,
  // normal ramp-down (~170ms), and fast ramp-down (~70ms) to eliminate back-EMF spikes on stop
  motor4.setRampRates(10.0f, 15.0f, 35.0f);
  motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
  motor4.stopImmediate();

  // Initialize all photo sensors
  for (int i = 0; i < 5; i++) {
    photo_sensors[i].begin();
  }

  // Record initial home sensor reading
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  // Configure button inputs (external pull-up circuits)
  pinMode(BTN_STEP_DIR_TRUE, INPUT);
  pinMode(BTN_HOME, INPUT);
  pinMode(BTN_STOP_STEP, INPUT);
  pinMode(BTN_STEP_DIR_FALSE, INPUT);

  Serial.println("==================================================================");
  Serial.println("=== STATION STRESS TEST (Continuous Carrier Cycling with IBT-2) ===");
  Serial.println("==================================================================");
  Serial.println("Driver: IBT-2 (BTS7960 43A) | Pins: 21(RPWM) 20(LPWM) 19(R_EN) 18(L_EN)");
  Serial.println("Profile: Smooth Ramp-Up (~250ms) + Fast Ramp-Down (~70ms) Active Brake");
  Serial.println("Btn 44: Motor 4 REVERSE [dir 1] (STARTS AT 25% -> cycles 50% / 75% / 100%)");
  Serial.println("Btn 45: SHORT = Move 1 Carrier | LONG (1s) = Continuous Stress Test (100% MAX SPEED)");
  Serial.println("Btn 46: STOP conveyor / Cancel test (if moving) | Toggle Motor 1 (if idle)");
  Serial.println("Btn 47: Motor 4 FORWARD [dir 0] (STARTS AT 25% -> cycles 50% / 75% / 100%)");
  Serial.println("Serial: 'X'/'H' = Stress Test (100%) | '1' = Move 1 (100%) | 'F'/'B' = Manual (25%)");
  Serial.print("Target Sensor: Photo [");
  Serial.print(HOME_SENSOR_INDEX);
  Serial.print("] on Pin ");
  Serial.print(photo_pins[HOME_SENSOR_INDEX]);
  Serial.print(" | Manual Speed: PWM ");
  Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
  Serial.print(" (");
  Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
  Serial.print("%) | Stress Test Speed: PWM ");
  Serial.print(SPEED_LEVELS[STRESS_TEST_SPEED_IDX]);
  Serial.print(" (");
  Serial.print(SPEED_PERCENT[STRESS_TEST_SPEED_IDX]);
  Serial.println("%)");
  Serial.print("Station Pause Delay: ");
  Serial.print(stressPauseDurationMs);
  Serial.print(" ms | Sensor Blanking Window: ");
  Serial.print(carrierEdgeFilterMs);
  Serial.println(" ms");
  Serial.println("==================================================================");
}

void loop() {
  blink.update();
  motor4.update(); // Non-blocking ramp and PWM generator for IBT-2
  button_update();
  stress_test_update();
  serial_update();
}

// --- BUTTON DEBOUNCE LOGIC ---
bool checkButton(uint8_t pin, bool &lastState, unsigned long &lastTime) {
  bool reading = digitalRead(pin);
  bool isPressed = false;

  if (reading != lastState && (millis() - lastTime > 50)) {
    if (reading == LOW) { // Active-low via external pull-up circuit
      isPressed = true;
    }
    lastState = reading;
    lastTime = millis();
  }
  return isPressed;
}

void button_update() {
  // 1. Button 44: Motor 4 REVERSE speed cycle (starts at 25% speed with ramp)
  if (checkButton(BTN_STEP_DIR_FALSE, lastBtn44, debounce44)) {
    if (stressTestActive || singleMoveActive) {
      stop_all_conveyor();
    }
    if (m4State == Motor4State::REVERSE) {
      m4RevSpeedIdx = (m4RevSpeedIdx + 1) % 4;
    } else {
      m4State = Motor4State::REVERSE;
      m4RevSpeedIdx = 0; // Starts at 25% (PWM 64)
    }
    motor4.setDir(1);
    motor4.setSpeed(SPEED_LEVELS[m4RevSpeedIdx]);
    motor4.move();

    Serial.print("Button (44): Motor 4 REVERSE Speed: ");
    Serial.print(SPEED_PERCENT[m4RevSpeedIdx]);
    Serial.print("% (PWM: ");
    Serial.print(SPEED_LEVELS[m4RevSpeedIdx]);
    Serial.println(")");
  }

  // 2. Button 45: Short Press = Move 1 Carrier, Long Press (>=1s) = Continuous Stress Test
  bool reading45 = digitalRead(BTN_HOME);
  if (reading45 != lastBtn45 && (millis() - debounce45 > 50)) {
    lastBtn45 = reading45;
    debounce45 = millis();

    if (reading45 == LOW) {
      // Pressed down (active-low)
      btnHomeIsHeld = true;
      btnHomePressTime = millis();
      btnHomeLongPressTriggered = false;
    } else {
      // Released (went HIGH)
      if (btnHomeIsHeld && !btnHomeLongPressTriggered) {
        // Short press detected: Move 1 carrier with ramped speed + fast ramp brake
        if (stressTestActive) {
          Serial.println("Button (45): Short press during Stress Test -> Stopping Test");
          stop_all_conveyor();
        } else {
          start_single_carrier_move();
        }
      }
      btnHomeIsHeld = false;
    }
  } else if (btnHomeIsHeld && !btnHomeLongPressTriggered) {
    if (millis() - btnHomePressTime >= LONG_PRESS_MS) {
      btnHomeLongPressTriggered = true;
      // Long press detected: Toggle Continuous Stress Test
      if (stressTestActive) {
        Serial.println("Button (45): Long press detected -> Stopping Stress Test...");
        stop_all_conveyor();
      } else {
        Serial.println("Button (45): Long press detected -> Starting STRESS TEST with IBT-2 Ramp Control!");
        start_stress_test();
      }
    }
  }

  // 3. Button 46: Stop conveyor if moving / stress testing, OR Toggle Motor 1 if idle
  if (checkButton(BTN_STOP_STEP, lastBtn46, debounce46)) {
    if (isConveyorMoving()) {
      Serial.println("Button (46): Conveyor active -> STOPPING (Fast ramp-down + Dynamic Brake)");
      stop_all_conveyor();
    } else {
      Serial.print("Button (46): Conveyor idle -> Toggle ");
      toggle_motor1();
    }
  }

  // 4. Button 47: Motor 4 FORWARD (Starts at 25% speed with ramp, cycles on subsequent presses)
  if (checkButton(BTN_STEP_DIR_TRUE, lastBtn47, debounce47)) {
    if (stressState == StressState::MOVING || singleMoveActive) {
      // If actively moving during automated test, cycle speed on the fly
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      motor4.move();

      Serial.print("Button (47): Test Speed adjusted to: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    } else {
      // Manual continuous FORWARD move
      if (m4State == Motor4State::FORWARD) {
        // If already moving forward, cycle speed: 25% -> 50% -> 75% -> 100%
        m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      } else {
        // Stopped or in reverse: Start moving FORWARD at 25% SPEED (PWM 64) with ramp-up
        m4State = Motor4State::FORWARD;
        m4FwdSpeedIdx = 0; // Starts at 25% (PWM 64)
      }

      motor4.setDir(0);
      motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      motor4.move();

      Serial.print("Button (47): Motor 4 FORWARD Speed: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    }
  }
}

// ============================================================================
// STRESS TEST & MOTION CONTROLLER
// ============================================================================

// Start continuous stress test: smooth ramp up to 100% max speed, fast ramp down brake at station, pause 1s, repeat
void start_stress_test() {
  stressTestActive = true;
  singleMoveActive = false;
  stressCycleCount = 0;
  stressState = StressState::MOVING;
  m4State = Motor4State::FORWARD;

  lastCarrierDetectTime = millis();
  stressMoveStartTime = millis();
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  // Smooth ramp launch forward at 100% MAX SPEED (prevents motor stall inrush current)
  motor4.setDir(0);
  motor4.setSpeed(SPEED_LEVELS[STRESS_TEST_SPEED_IDX]);
  motor4.move();

  Serial.println("==================================================================");
  Serial.print(">>> [STRESS TEST STARTED] Speed: PWM ");
  Serial.print(SPEED_LEVELS[STRESS_TEST_SPEED_IDX]);
  Serial.println(" (100% MAX SPEED) | Smooth Ramp-Up + Fast Ramp-Down Brake | 1s Pause");
  Serial.println("==================================================================");
}

// Start moving 1 carrier: smooth ramp launch at 100% MAX SPEED, fast ramp-down brake upon sensor trigger
void start_single_carrier_move() {
  stressTestActive = false;
  stressState = StressState::IDLE;
  singleMoveActive = true;
  m4State = Motor4State::FORWARD;

  lastCarrierDetectTime = millis();
  stressMoveStartTime = millis();
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  motor4.setDir(0);
  motor4.setSpeed(SPEED_LEVELS[STRESS_TEST_SPEED_IDX]);
  motor4.move();

  Serial.println("==================================================================");
  Serial.print(">>> [MOVE 1 CARRIER STARTED] Speed: PWM ");
  Serial.print(SPEED_LEVELS[STRESS_TEST_SPEED_IDX]);
  Serial.println(" (100% MAX SPEED) with smooth ramp-up, moving to next carrier...");
  Serial.println("==================================================================");
}

// Stop conveyor safely with fast ramp-down and active dynamic brake
void stop_all_conveyor() {
  motor4.brake(true); // Fast ramp-down to 0, then engage active dynamic brake
  stressTestActive = false;
  stressState = StressState::IDLE;
  singleMoveActive = false;
  m4State = Motor4State::STOPPED;

  Serial.println(">>> [CONVEYOR STOPPED] Fast ramp-down applied -> Active dynamic brake engaged.");
}

// Stress Test & Single Move update loop
void stress_test_update() {
  bool currentDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();
  bool sensorTriggered = (!prevHomeSensorDetected && currentDetected);

  // --- 1. CONTINUOUS STRESS TEST HANDLER ---
  if (stressTestActive) {
    if (stressState == StressState::MOVING) {
      if (sensorTriggered) {
        // Check if outside the startup edge filter blanking window
        if (millis() - lastCarrierDetectTime >= carrierEdgeFilterMs) {
          // FAST RAMP-DOWN THEN ACTIVE BRAKE (Eliminates inductive back-EMF spike while stopping fast)
          motor4.brake(true);

          stressCycleCount++;
          stressPauseStartTime = millis();
          stressState = StressState::PAUSED;
          lastCarrierDetectTime = millis();

          unsigned long transitTime = millis() - stressMoveStartTime;

          Serial.println("------------------------------------------------------------------");
          Serial.print(">>> [STRESS TEST] Cycle #");
          Serial.print(stressCycleCount);
          Serial.print(" reached station in ");
          Serial.print(transitTime);
          Serial.println(" ms.");
          Serial.print(">>> FAST RAMP-DOWN + ACTIVE DYNAMIC BRAKE HIT! Pausing for ");
          Serial.print(stressPauseDurationMs);
          Serial.println(" ms...");
          Serial.println("------------------------------------------------------------------");
        } else {
          Serial.print("[Filter] Ignored retrigger inside blanking window (");
          Serial.print(millis() - lastCarrierDetectTime);
          Serial.println(" ms)");
        }
      }
    } else if (stressState == StressState::PAUSED) {
      // Check if station pause delay has elapsed
      if (millis() - stressPauseStartTime >= stressPauseDurationMs) {
        Serial.print(">>> [STRESS TEST] Pause complete. Launching Cycle #");
        Serial.print(stressCycleCount + 1);
        Serial.println(" with smooth ramp-up...");

        lastCarrierDetectTime = millis();
        stressMoveStartTime = millis();
        stressState = StressState::MOVING;

        // Smooth ramped launch at 100% MAX SPEED
        motor4.setDir(0);
        motor4.setSpeed(SPEED_LEVELS[STRESS_TEST_SPEED_IDX]);
        motor4.move();
      }
    }
  }

  // --- 2. SINGLE CARRIER MOVE HANDLER ---
  if (singleMoveActive) {
    if (sensorTriggered) {
      if (millis() - lastCarrierDetectTime >= carrierEdgeFilterMs) {
        // Fast ramp-down and dynamic brake
        motor4.brake(true);
        singleMoveActive = false;
        m4State = Motor4State::STOPPED;

        unsigned long transitTime = millis() - stressMoveStartTime;
        Serial.println("==================================================================");
        Serial.print(">>> [MOVE 1 CARRIER COMPLETE] Reached sensor in ");
        Serial.print(transitTime);
        Serial.println(" ms.");
        Serial.println(">>> FAST RAMP-DOWN + ACTIVE DYNAMIC BRAKE ENGAGED! Halted cleanly at station.");
        Serial.println("==================================================================");
      } else {
        Serial.print("[Filter] Ignored edge inside blanking window (");
        Serial.print(millis() - lastCarrierDetectTime);
        Serial.println(" ms)");
      }
    }
  }

  prevHomeSensorDetected = currentDetected;
}

// Check if conveyor is actively running or ramping
bool isConveyorMoving() {
  return stressTestActive || singleMoveActive || (m4State != Motor4State::STOPPED) || motor4.isRunning() || motor4.isRamping();
}

// Toggle Motor 1 (Linear Actuator) Forward/Up vs Backward/Down
void toggle_motor1() {
  if (m1IsForward) {
    Serial.println("Motor 1 -> BACKWARD / DOWN");
    motor1.setDir(0);
    motor1.move();
    m1IsForward = false;
  } else {
    Serial.println("Motor 1 -> FORWARD / UP");
    motor1.setDir(1);
    motor1.move();
    m1IsForward = true;
  }
}

// Print Sensor Readings & Motor Status
void print_sensor_status() {
  Serial.print("Sensors: [");
  for (int i = 0; i < 5; i++) {
    Serial.print("P");
    Serial.print(i);
    Serial.print(":");
    Serial.print(photo_sensors[i].isDetected() ? "DET" : "---");
    if (i < 4) Serial.print(" | ");
  }
  Serial.print("] | Stress State: ");
  if (stressState == StressState::MOVING) Serial.print("MOVING");
  else if (stressState == StressState::PAUSED) Serial.print("PAUSED (Braking)");
  else Serial.print("IDLE");
  Serial.print(" | Motor4 PWM: ");
  Serial.print(motor4.getCurrentSpeed());
  Serial.print("/");
  Serial.print(motor4.getTargetSpeed());
  Serial.print(" | Cycles: ");
  Serial.println(stressCycleCount);
}

void print_help() {
  Serial.println("--- Commands Menu ---");
  Serial.println(" 'X' / 'H' : Start / Stop Stress Test (100% MAX SPEED)");
  Serial.println(" '1'       : Move 1 Carrier (100% MAX SPEED + Smooth Ramp-Up + Fast Ramp-Down Brake)");
  Serial.println(" 'F'       : Conveyor FORWARD (Starts at 25% / cycles 25%->50%->75%->100%)");
  Serial.println(" 'B'       : Conveyor REVERSE (Starts at 25% / cycles 25%->50%->75%->100%)");
  Serial.println(" 'S'       : Stop Conveyor (Normal Ramp-Down)");
  Serial.println(" 'K'       : Hit Fast Ramp-Down + Dynamic Brake");
  Serial.println(" '!'       : Emergency Immediate Brake (no ramp)");
  Serial.println(" 'T'       : Toggle Motor 1 (Linear Actuator UP/DOWN)");
  Serial.println(" '+' / '-' : Increase / Decrease Speed (25%, 50%, 75%, 100%)");
  Serial.println(" '<' / '>' : Adjust Station Pause Duration (-250ms / +250ms)");
  Serial.println(" '[' / ']' : Adjust Carrier Edge Blanking Filter (-50ms / +50ms)");
  Serial.println(" 'R'       : Read all Photoelectric Sensors & Motor State");
  Serial.println(" '?'       : Print this Help Menu");
}

// --- SERIAL INTERACTION ---
void serial_update() {
  if (Serial.available() > 0) {
    char c = Serial.read();
    if (c == 'X' || c == 'x' || c == 'H' || c == 'h') {
      if (stressTestActive) {
        Serial.println("Serial: Stopping Stress Test...");
        stop_all_conveyor();
      } else {
        Serial.println("Serial: Starting Stress Test with IBT-2 Ramp Control!");
        start_stress_test();
      }
    } else if (c == '1') {
      if (stressTestActive) stop_all_conveyor();
      start_single_carrier_move();
    } else if (c == 'S' || c == 's') {
      Serial.println("Serial: Conveyor STOP requested (Normal Ramp-Down).");
      motor4.stop(false);
      stressTestActive = false;
      stressState = StressState::IDLE;
      singleMoveActive = false;
      m4State = Motor4State::STOPPED;
    } else if (c == 'K' || c == 'k') {
      Serial.println("Serial: Engaging Fast Ramp-Down + Dynamic Brake.");
      motor4.brake(true);
      m4State = Motor4State::STOPPED;
    } else if (c == '!') {
      Serial.println("Serial: EMERGENCY IMMEDIATE BRAKE (no ramp)!");
      motor4.brakeImmediate();
      stressTestActive = false;
      stressState = StressState::IDLE;
      singleMoveActive = false;
      m4State = Motor4State::STOPPED;
    } else if (c == 'B' || c == 'b') {
      if (stressTestActive || singleMoveActive) stop_all_conveyor();
      if (m4State == Motor4State::REVERSE) {
        m4RevSpeedIdx = (m4RevSpeedIdx + 1) % 4;
      } else {
        m4State = Motor4State::REVERSE;
        m4RevSpeedIdx = 0; // Starts at 25% (PWM 64)
      }
      motor4.setDir(1);
      motor4.setSpeed(SPEED_LEVELS[m4RevSpeedIdx]);
      motor4.move();
      Serial.print("Serial: Conveyor REVERSE Speed: ");
      Serial.print(SPEED_PERCENT[m4RevSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4RevSpeedIdx]);
      Serial.println(")");
    } else if (c == 'F' || c == 'f') {
      if (stressTestActive || singleMoveActive) stop_all_conveyor();
      if (m4State == Motor4State::FORWARD) {
        m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      } else {
        m4State = Motor4State::FORWARD;
        m4FwdSpeedIdx = 0; // Starts at 25% (PWM 64)
      }
      motor4.setDir(0);
      motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      motor4.move();
      Serial.print("Serial: Conveyor FORWARD Speed: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    } else if (c == 'T' || c == 't') {
      Serial.print("Serial: Toggle ");
      toggle_motor1();
    } else if (c == '+' || c == '=') {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.print("Forward/Test Speed set to: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    } else if (c == '-' || c == '_') {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 3) % 4;
      motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.print("Forward/Test Speed set to: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    } else if (c == '>' || c == '.') {
      stressPauseDurationMs += 250;
      Serial.print("Station Pause Delay set to: ");
      Serial.print(stressPauseDurationMs);
      Serial.println(" ms");
    } else if (c == '<' || c == ',') {
      if (stressPauseDurationMs >= 250) stressPauseDurationMs -= 250;
      Serial.print("Station Pause Delay set to: ");
      Serial.print(stressPauseDurationMs);
      Serial.println(" ms");
    } else if (c == ']' || c == '}') {
      carrierEdgeFilterMs += 50;
      Serial.print("Carrier Edge Filter Window set to: ");
      Serial.print(carrierEdgeFilterMs);
      Serial.println(" ms");
    } else if (c == '[' || c == '{') {
      if (carrierEdgeFilterMs >= 100) carrierEdgeFilterMs -= 50;
      Serial.print("Carrier Edge Filter Window set to: ");
      Serial.print(carrierEdgeFilterMs);
      Serial.println(" ms");
    } else if (c == 'R' || c == 'r') {
      print_sensor_status();
    } else if (c == '?') {
      print_help();
    }
  }
}
