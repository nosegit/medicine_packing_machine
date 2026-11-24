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
 * Motor 4 (Conveyor): IBT-2 driver (BTS7960)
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
 * Photoelectric Sensor Pins (E18 Infrared - as in station_test.cpp)
 * Array size: 5 sensors
 *   photo_sensors[0]: Pin 30 (Station 0)
 *   photo_sensors[1]: Pin 31 (Station 1 / Photo 1)
 *   photo_sensors[2]: Pin 32 (Station 2)
 *   photo_sensors[3]: Pin 33 (Station 3)
 *   photo_sensors[4]: Pin 34 (Conveyor belt index / Home)
 */
uint8_t photo_pins[5] = {30, 31, 32, 33, 34};
E18Sensor photo_sensors[5] = {
  E18Sensor(photo_pins[0]),
  E18Sensor(photo_pins[1]),
  E18Sensor(photo_pins[2]),
  E18Sensor(photo_pins[3]),
  E18Sensor(photo_pins[4])
};

// Target sensor for homing: Photo 1 (Pin 31, photo_sensors[1])
#define HOME_SENSOR_INDEX 0

/*
 * Button Pins (44: Reverse, 45: Home, 46: Stop, 47: Forward)
 */
#define BTN_STEP_DIR_FALSE 44 // Button 44: Motor 4 (Conveyor) Reverse (speed cycle)
#define BTN_HOME           45 // Button 45: Set Home (Move conveyor forward until Photo 1 detect)
#define BTN_STOP_STEP      46 // Button 46: Motor 4 (Conveyor) Stop / Cancel Homing
#define BTN_STEP_DIR_TRUE  47 // Button 47: Motor 4 (Conveyor) Forward (speed cycle)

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

// Homing Speeds
#define HOMING_SPEED_PWM     64
#define MULTI_CARRIER_SPEED  255
#define homing_speed_pwm     HOMING_SPEED_PWM
#define multi_carrier_speed  MULTI_CARRIER_SPEED

// Motor 4 Acceleration / Deceleration Ramp Settings
#define RAMP_INTERVAL_MS       20    // Ramp calculation interval in ms (50 Hz)
#define RAMP_ACCEL_PWM         8.0f  // PWM increase per interval (0 -> 255 in ~640ms)
#define RAMP_DECEL_HOME_PWM    1.5f  // Slow gentle rampdown for approaching home position
#define RAMP_DECEL_FAST_PWM    10.0f // Fast rampdown for emergency stop / normal stop
#define RAMP_DECEL_PWM         RAMP_DECEL_HOME_PWM // Backward compatibility

// Ramp State Variables
bool          motorRunning      = false;
uint8_t       motorDir          = 0;     // 0 = Forward, 1 = Reverse
uint8_t       motorTargetSpeed  = 0;     // Target PWM (0 - 255)
float         motorCurrentSpeed = 0.0f;  // Current ramping PWM (0.0 - 255.0)
float         motorDecelRate    = RAMP_DECEL_FAST_PWM; // Active deceleration rate
unsigned long lastRampTime      = 0;

// Carrier count & Long Press settings
const uint8_t TOTAL_CARRIERS         = 16;   // 16 carriers on the conveyor (1 full rotation)
const unsigned long LONG_PRESS_MS    = 1000; // Hold Button 45 for >= 1s to trigger 16-carrier rotation
// Edge filter: ignore sensor edge within this window to reject chatter and startup retrigger
unsigned long carrierEdgeFilterMs    = 1500;  // 250ms window (rejects chatter/retrigger without delaying next carrier)

enum class Motor4State {
  STOPPED,
  FORWARD,
  REVERSE
};

Motor4State m4State = Motor4State::STOPPED;
uint8_t m4FwdSpeedIdx = 0;
uint8_t m4RevSpeedIdx = 0;

// Carrier Movement State
bool          carrierMoveActive      = false;
bool          carrierMoveComplete    = false;
uint8_t       carrierTargetCount     = 0;
uint8_t       carrierCurrentCount    = 0;
bool          prevHomeSensorDetected = false;
unsigned long lastCarrierDetectTime  = 0;

// Button 45 Long Press tracking
unsigned long btnHomePressTime = 0;
bool btnHomeIsHeld = false;
bool btnHomeLongPressTriggered = false;

// Motor 1 (Linear Actuator) State
bool m1IsForward = false;

// Function declarations
bool checkButton(uint8_t pin, bool &lastState, unsigned long &lastTime);
void button_update();
void carrier_motion_update();
void serial_update();
void print_sensor_status();
void toggle_motor1();
bool isConveyorMoving();

// Motion API
bool move_n_carrier(uint8_t n);
bool home_function();
inline bool home() { return home_function(); }
void start_move_carrier(uint8_t n);
void cancel_move_carrier();
bool is_carrier_moving();

// Motor 4 Ramp Control
void motor_ramp_update();
void setMotorDrive(uint8_t dir, uint8_t speed);
void setMotorSpeed(uint8_t speed, float decelRate = RAMP_DECEL_FAST_PWM);
void stopMotorRamp(float decelRate = RAMP_DECEL_FAST_PWM);
void stopMotorImmediate();

void setup() {
  blink.begin();
  Serial.begin(115200);

  // Initialize motors
  motor1.begin();
  motor1.setSpeed(255);

  motor4.begin();
  motor4.setRampRates(255.0f, 255.0f, 255.0f); // Allow external tuned ramp control
  motor4.setSpeed(0);
  motor4.stop();

  // Initialize all photo sensors (as in station_test.cpp)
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

  Serial.println("=== Station Test Home (Move N Carrier & Homing Controller - IBT-2) ===");
  Serial.println("Conveyor Driver: IBT-2 (Pins: 21 RPWM, 20 LPWM, 19 R_EN, 18 L_EN)");
  Serial.println("Function: move_n_carrier(n) | For Home: move_n_carrier(16)");
  Serial.println("Btn 44: Motor 4 REVERSE [dir 1] (Cycle 25% / 50% / 75% / 100%, Ramped)");
  Serial.println("Btn 45: SHORT PRESS = Move 1 Carrier | LONG PRESS (1s) = HOME (16 Carriers)");
  Serial.println("Btn 46: STOP conveyor (if moving) | Toggle Motor 1 UP/DOWN (if conveyor idle)");
  Serial.println("Btn 47: Motor 4 FORWARD [dir 0] (Cycle 25% / 50% / 75% / 100%, Ramped)");
  Serial.println("Serial commands: 'H' = Home (16) | '1'..'9' = Move N | 'T' = Toggle M1 | 'S' = Stop | 'F' = Fwd | 'B' = Rev | 'R' = Sensors");
  Serial.print("Target sensor: Photo [");
  Serial.print(HOME_SENSOR_INDEX);
  Serial.print("] on Pin ");
  Serial.print(photo_pins[HOME_SENSOR_INDEX]);
  Serial.print(" | Speeds: Crawl PWM ");
  Serial.print(HOMING_SPEED_PWM);
  Serial.print(", Max PWM ");
  Serial.println(MULTI_CARRIER_SPEED);
  Serial.print("Startup Blanking Filter: ");
  Serial.print(carrierEdgeFilterMs);
  Serial.println(" ms");
  Serial.print("Ramp: Accel +");
  Serial.print((int)(RAMP_ACCEL_PWM * (1000 / RAMP_INTERVAL_MS)));
  Serial.print(" PWM/s | Decel Home -");
  Serial.print((int)(RAMP_DECEL_HOME_PWM * (1000 / RAMP_INTERVAL_MS)));
  Serial.print(" PWM/s | Decel Fast -");
  Serial.print((int)(RAMP_DECEL_FAST_PWM * (1000 / RAMP_INTERVAL_MS)));
  Serial.println(" PWM/s");
}

void loop() {
  blink.update();
  button_update();
  carrier_motion_update();
  motor_ramp_update();
  motor4.update(); // Maintain IBT-2 soft PWM and continuous enable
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
  // 1. Button 44: Motor 4 REVERSE at 25/50/75/100 speed (cycle on press)
  if (checkButton(BTN_STEP_DIR_FALSE, lastBtn44, debounce44)) {
    if (carrierMoveActive) {
      cancel_move_carrier();
    }
    if (m4State == Motor4State::REVERSE) {
      m4RevSpeedIdx = (m4RevSpeedIdx + 1) % 4;
    } else {
      m4State = Motor4State::REVERSE;
      m4RevSpeedIdx = 0;
    }
    setMotorDrive(1, SPEED_LEVELS[m4RevSpeedIdx]);

    Serial.print("Button (44): Motor 4 REVERSE Speed: ");
    Serial.print(SPEED_PERCENT[m4RevSpeedIdx]);
    Serial.print("% (PWM: ");
    Serial.print(SPEED_LEVELS[m4RevSpeedIdx]);
    Serial.println(")");
  }

  // 2. Button 45: Short Press = Move 1 Carrier, Long Press (>=1s) = HOME (16 Carriers)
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
        // Short press detected: Move 1 carrier
        start_move_carrier(1);
      }
      btnHomeIsHeld = false;
    }
  } else if (btnHomeIsHeld && !btnHomeLongPressTriggered) {
    if (millis() - btnHomePressTime >= LONG_PRESS_MS) {
      btnHomeLongPressTriggered = true;
      // Long press detected: HOME (16 carriers)
      start_move_carrier(TOTAL_CARRIERS);
    }
  }

  // 3. Button 46: Stop conveyor if moving, OR Toggle Motor 1 if conveyor is not moving
  if (checkButton(BTN_STOP_STEP, lastBtn46, debounce46)) {
    if (isConveyorMoving()) {
      Serial.println("Button (46): Conveyor is MOVING -> STOPPING (Cancelled)");
      cancel_move_carrier();
      stopMotorRamp();
      m4State = Motor4State::STOPPED;
      m4FwdSpeedIdx = 0;
      m4RevSpeedIdx = 0;
    } else {
      Serial.print("Button (46): Conveyor is IDLE -> Toggle ");
      toggle_motor1();
    }
  }

  // 4. Button 47: Motor 4 FORWARD at 25/50/75/100 speed (cycle on press)
  if (checkButton(BTN_STEP_DIR_TRUE, lastBtn47, debounce47)) {
    if (carrierMoveActive) {
      // If moving carriers, cycle speed on the fly!
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      setMotorSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);

      Serial.print("Button (47): Carrier Move Speed: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    } else {
      if (m4State == Motor4State::FORWARD) {
        m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      } else {
        m4State = Motor4State::FORWARD;
        m4FwdSpeedIdx = 0;
      }
      setMotorDrive(0, SPEED_LEVELS[m4FwdSpeedIdx]);

      Serial.print("Button (47): Motor 4 FORWARD Speed: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    }
  }
}

// ============================================================================
// CARRIER MOTION API: move_n_carrier(n) & home_function()
// ============================================================================

// Initiate moving N carriers (N=16 for home / full rotation)
void start_move_carrier(uint8_t n) {
  if (n == 0) {
    cancel_move_carrier();
    return;
  }
  carrierTargetCount = n;
  carrierCurrentCount = 0;
  lastCarrierDetectTime = millis(); // 1.5s startup blanking to clear current carrier & hole
  carrierMoveActive = true;
  carrierMoveComplete = false;
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  uint8_t runSpeed = (n > 1) ? MULTI_CARRIER_SPEED : HOMING_SPEED_PWM;
  m4State = Motor4State::FORWARD;
  setMotorDrive(0, runSpeed);

  Serial.println("==================================================");
  if (n == TOTAL_CARRIERS) {
    Serial.print(">>> MOVE HOME (16 CARRIERS) STARTED -> Target PWM: ");
  } else {
    Serial.print(">>> MOVE N CARRIER (N=");
    Serial.print(n);
    Serial.print(") STARTED -> Target PWM: ");
  }
  Serial.print(runSpeed);
  Serial.println(", Ramping up...");
}

// Cancel carrier movement
void cancel_move_carrier() {
  if (carrierMoveActive) {
    Serial.println(">>> Carrier move CANCELLED.");
    carrierMoveActive = false;
    carrierMoveComplete = false;
    carrierCurrentCount = 0;
  }
}

bool is_carrier_moving() {
  return carrierMoveActive;
}

// Function to move N carriers (non-blocking).
// Call it with n; returns true when n carriers have completed, false while running.
bool move_n_carrier(uint8_t n) {
  if (!carrierMoveActive) {
    start_move_carrier(n);
    return false;
  }

  return carrierMoveComplete;
}

// For home is 16 CARRIER
bool home_function() {
  if (!carrierMoveActive) {
    start_move_carrier(TOTAL_CARRIERS);
    return false;
  }
  return carrierMoveComplete;
}

// Motion loop update: tracks sensor edges, applies blanking, and handles deceleration
void carrier_motion_update() {
  if (!carrierMoveActive) {
    return;
  }

  bool currentDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  // Check if signal transitioned from undetect (false) to detect (true)
  if (!prevHomeSensorDetected && currentDetected) {
    // Only accept edge after carrierEdgeFilterMs has elapsed (filters startup & carrier holes)
    if (millis() - lastCarrierDetectTime >= carrierEdgeFilterMs) {
      lastCarrierDetectTime = millis();
      carrierCurrentCount++;

      Serial.print(">>> Carrier detected: ");
      Serial.print(carrierCurrentCount);
      Serial.print(" / ");
      Serial.println(carrierTargetCount);

      if (carrierCurrentCount >= carrierTargetCount) {
        stopMotorImmediate();
        m4State = Motor4State::STOPPED;
        carrierMoveActive = false;
        carrierMoveComplete = true;

        Serial.println("==================================================");
        if (carrierTargetCount == TOTAL_CARRIERS) {
          Serial.println(">>> HOME REACHED (16 CARRIERS COMPLETE)!");
        } else {
          Serial.print(">>> MOVE COMPLETE (");
          Serial.print(carrierCurrentCount);
          Serial.println(" carriers passed)!");
        }
        Serial.println(">>> Conveyor STOPPED at target position.");
        Serial.println("==================================================");
      } else if (carrierTargetCount > 1 && carrierCurrentCount == carrierTargetCount - 1) {
        // Slow ramp down on approach to last carrier to eliminate inertia
        setMotorSpeed(HOMING_SPEED_PWM, RAMP_DECEL_HOME_PWM);
        Serial.print(">>> Approaching last carrier (");
        Serial.print(carrierTargetCount);
        Serial.print("): Slow ramping down to HOMING_SPEED_PWM (PWM: ");
        Serial.print(HOMING_SPEED_PWM);
        Serial.println(") to eliminate inertia...");
      }
    } else {
      Serial.print("Ignored edge within filter window (");
      Serial.print(millis() - lastCarrierDetectTime);
      Serial.print(" ms < ");
      Serial.print(carrierEdgeFilterMs);
      Serial.println(" ms)");
    }
  }

  prevHomeSensorDetected = currentDetected;
}

// --- MOTOR 4 RAMP CONTROL FUNCTIONS ---
void setMotorDrive(uint8_t dir, uint8_t speed) {
  if (motorRunning && motorDir != dir && motorCurrentSpeed > 20.0f) {
    motorCurrentSpeed = 0.0f;
    motor4.setSpeed(0);
  }
  motorDir = dir;
  motorTargetSpeed = speed;
  motorDecelRate = RAMP_DECEL_FAST_PWM;
  motorRunning = true;
  motor4.setDir(dir);
  motor4.setSpeed((uint8_t)motorCurrentSpeed);
  motor4.move();
}

void setMotorSpeed(uint8_t speed, float decelRate) {
  motorTargetSpeed = speed;
  motorDecelRate = decelRate;
  if (!motorRunning) {
    motorRunning = true;
    motor4.move();
  }
}

void stopMotorRamp(float decelRate) {
  motorRunning = false;
  motorTargetSpeed = 0;
  motorDecelRate = decelRate;
}

void stopMotorImmediate() {
  motorRunning = false;
  motorTargetSpeed = 0;
  motorCurrentSpeed = 0.0f;
  motor4.brake(); // Active low-side dynamic brake on IBT-2
}

void motor_ramp_update() {
  unsigned long now = millis();
  if (now - lastRampTime < RAMP_INTERVAL_MS) {
    return;
  }
  lastRampTime = now;

  float targetPWM = motorRunning ? (float)motorTargetSpeed : 0.0f;

  if (motorCurrentSpeed < targetPWM) {
    motorCurrentSpeed += RAMP_ACCEL_PWM;
    if (motorCurrentSpeed > targetPWM) {
      motorCurrentSpeed = targetPWM;
    }
    motor4.setSpeed((uint8_t)motorCurrentSpeed);
  } else if (motorCurrentSpeed > targetPWM) {
    motorCurrentSpeed -= motorDecelRate;
    if (motorCurrentSpeed < targetPWM) {
      motorCurrentSpeed = targetPWM;
    }
    motor4.setSpeed((uint8_t)motorCurrentSpeed);
  }

  // Once decelerated to 0 when stopped, engage electronic dynamic brake
  if (!motorRunning && motorCurrentSpeed <= 0.0f) {
    motor4.brake();
  }
}

// Check if conveyor is actively moving or ramping
bool isConveyorMoving() {
  return carrierMoveActive || motorRunning || (m4State != Motor4State::STOPPED) || (motorCurrentSpeed > 0.0f);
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

// --- OPTIONAL SERIAL INTERACTION ---
void serial_update() {
  if (Serial.available() > 0) {
    char c = Serial.read();
    if (c == 'H' || c == 'h') {
      home_function(); // Move 16 carriers (HOME)
    } else if (c == 'C' || c == 'c') {
      start_move_carrier(TOTAL_CARRIERS); // 16 carriers
    } else if (c >= '1' && c <= '9') {
      start_move_carrier(c - '0'); // Move 1..9 carriers
    } else if (c == 'T' || c == 't') {
      Serial.print("Serial: Toggle ");
      toggle_motor1();
    } else if (c == '+' || c == '=') {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      if (carrierMoveActive || m4State == Motor4State::FORWARD) {
        setMotorSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      }
      Serial.print("Forward/Move Speed set to: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    } else if (c == '-' || c == '_') {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 3) % 4;
      if (carrierMoveActive || m4State == Motor4State::FORWARD) {
        setMotorSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      }
      Serial.print("Forward/Move Speed set to: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    } else if (c == ']' || c == '}') {
      carrierEdgeFilterMs += 50;
      Serial.print("Edge Filter Window set to: ");
      Serial.print(carrierEdgeFilterMs);
      Serial.println(" ms");
    } else if (c == '[' || c == '{') {
      if (carrierEdgeFilterMs >= 100) carrierEdgeFilterMs -= 50;
      Serial.print("Edge Filter Window set to: ");
      Serial.print(carrierEdgeFilterMs);
      Serial.println(" ms");
    } else if (c == 'F' || c == 'f') {
      if (carrierMoveActive) cancel_move_carrier();
      if (m4State == Motor4State::FORWARD) {
        m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
        setMotorSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      } else {
        m4State = Motor4State::FORWARD;
        m4FwdSpeedIdx = 0;
        setMotorDrive(0, SPEED_LEVELS[m4FwdSpeedIdx]);
      }
      Serial.print("Serial: Conveyor FORWARD Speed: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println(")");
    } else if (c == 'B' || c == 'b') {
      if (carrierMoveActive) cancel_move_carrier();
      if (m4State == Motor4State::REVERSE) {
        m4RevSpeedIdx = (m4RevSpeedIdx + 1) % 4;
        setMotorSpeed(SPEED_LEVELS[m4RevSpeedIdx]);
      } else {
        m4State = Motor4State::REVERSE;
        m4RevSpeedIdx = 0;
        setMotorDrive(1, SPEED_LEVELS[m4RevSpeedIdx]);
      }
      Serial.print("Serial: Conveyor REVERSE Speed: ");
      Serial.print(SPEED_PERCENT[m4RevSpeedIdx]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[m4RevSpeedIdx]);
      Serial.println(")");
    } else if (c == 'S' || c == 's') {
      Serial.println("Serial: Conveyor STOPPING (Cancelled)");
      cancel_move_carrier();
      stopMotorRamp();
      m4State = Motor4State::STOPPED;
      m4FwdSpeedIdx = 0;
      m4RevSpeedIdx = 0;
    } else if (c == 'R' || c == 'r') {
      print_sensor_status();
    }
  }
}

void print_sensor_status() {
  Serial.println("--- Photo Sensor Status ---");
  for (int i = 0; i < 5; i++) {
    Serial.print("Sensor [");
    Serial.print(i);
    Serial.print("] (Pin ");
    Serial.print(photo_pins[i]);
    Serial.print("): ");

    if (photo_sensors[i].isDetected()) {
      Serial.println("DETECTED (BLOCKED)");
    } else {
      Serial.println("UNDETECTED (CLEAR)");
    }
  }
  Serial.println("---------------------------");
}
