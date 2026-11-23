#include <Arduino.h>
#include "Blinker.h"
#include "L298NDriver.h"
#include "E18Sensor.h"

/* Blinker Heartbeat */
Blinker blink;

/*
 * Linear Motor Pins (Same pins as station_test2.cpp & station_test.cpp)
 * Motor 1 (Station 1): EN 4, IN1 24, IN2 25
 * Motor 4 (Station 3 / Conveyor): EN 6, IN1 28, IN2 29
 */
#define M1_EN  4
#define M1_IN1 24
#define M1_IN2 25

#define M4_EN  6
#define M4_IN1 28
#define M4_IN2 29

L298NDriver motor1(M1_EN, M1_IN1, M1_IN2);
L298NDriver motor4(M4_EN, M4_IN1, M4_IN2);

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
#define RAMP_INTERVAL_MS     10    // Ramp calculation interval in ms (100 Hz)
#define RAMP_ACCEL_PWM       8.0f  // PWM increase per 10ms (0 -> 255 in ~320ms)
#define RAMP_DECEL_PWM       10.0f // PWM decrease per 10ms (255 -> 0 in ~255ms)

// Ramp State Variables
bool          motorRunning      = false;
uint8_t       motorDir          = 0;     // 0 = Forward, 1 = Reverse
uint8_t       motorTargetSpeed  = 0;     // Target PWM (0 - 255)
float         motorCurrentSpeed = 0.0f;  // Current ramping PWM (0.0 - 255.0)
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

// Homing & Full Rotation state tracking
bool isHoming = false;
bool prevHomeSensorDetected = false;
uint8_t targetCarrierCount = 1;
uint8_t currentCarrierCount = 0;
unsigned long lastCarrierDetectTime = 0;

// Button 45 Long Press tracking
unsigned long btnHomePressTime = 0;
bool btnHomeIsHeld = false;
bool btnHomeLongPressTriggered = false;

// Function declarations
bool checkButton(uint8_t pin, bool &lastState, unsigned long &lastTime);
void button_update();
void home_update();
void serial_update();
void print_sensor_status();
void startHoming(uint8_t carriers);
void motor_ramp_update();
void setMotorDrive(uint8_t dir, uint8_t speed);
void setMotorSpeed(uint8_t speed);
void stopMotorRamp();
void stopMotorImmediate();

void setup() {
  blink.begin();
  Serial.begin(115200);

  // Initialize motors
  motor1.begin();
  motor1.setSpeed(255);

  motor4.begin();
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

  Serial.println("=== Station Test Home (Conveyor Homing & Full Rotation Ready) ===");
  Serial.println("Btn 44: Motor 4 (Conveyor) REVERSE [dir 1] (Cycle 25% / 50% / 75% / 100%, Ramped)");
  Serial.println("Btn 45: SHORT PRESS = SET HOME | LONG PRESS (1s) = FULL ROTATION (16 carriers, ramp up/down)");
  Serial.println("Btn 46: Motor 4 (Conveyor) STOP / Cancel Homing (Ramped deceleration)");
  Serial.println("Btn 47: Motor 4 (Conveyor) FORWARD [dir 0] (Cycle 25% / 50% / 75% / 100%, Ramped)");
  Serial.println("Serial commands: 'H' = Home (1) | 'C' = Full Rotation (16) | '+' / '-' = Speed | 'F' = Fwd | 'B' = Rev | 'S' = Stop | 'R' = Read sensors");
  Serial.print("Homing target sensor: Photo [");
  Serial.print(HOME_SENSOR_INDEX);
  Serial.print("] on Pin ");
  Serial.print(photo_pins[HOME_SENSOR_INDEX]);
  Serial.print(" (Homing PWM: ");
  Serial.print(HOMING_SPEED_PWM);
  Serial.print(", Multi-carrier PWM: ");
  Serial.print(MULTI_CARRIER_SPEED);
  Serial.println(")");
  Serial.print("Ramp: Accel +");
  Serial.print((int)(RAMP_ACCEL_PWM * 100));
  Serial.print(" PWM/s, Decel -");
  Serial.print((int)(RAMP_DECEL_PWM * 100));
  Serial.println(" PWM/s");
}

void loop() {
  blink.update();
  button_update();
  home_update();
  motor_ramp_update();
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
    isHoming = false; // Cancel homing if manual button pressed
    currentCarrierCount = 0;
    if (m4State == Motor4State::REVERSE) {
      m4RevSpeedIdx = (m4RevSpeedIdx + 1) % 4;
    } else {
      m4State = Motor4State::REVERSE;
      m4RevSpeedIdx = 0;
    }
    setMotorDrive(1, SPEED_LEVELS[m4RevSpeedIdx]);

    Serial.print("Button (44): Motor 4 REVERSE Target Speed: ");
    Serial.print(SPEED_PERCENT[m4RevSpeedIdx]);
    Serial.print("% (PWM: ");
    Serial.print(SPEED_LEVELS[m4RevSpeedIdx]);
    Serial.println(")");
  }

  // 2. Button 45: Short Press = SET HOME (1 carrier), Long Press (>=1s) = FULL ROTATION (16 carriers)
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
        // Short press detected: Standard Set Home (1 carrier)
        startHoming(1);
      }
      btnHomeIsHeld = false;
    }
  } else if (btnHomeIsHeld && !btnHomeLongPressTriggered) {
    if (millis() - btnHomePressTime >= LONG_PRESS_MS) {
      btnHomeLongPressTriggered = true;
      // Long press detected: Full rotation (16 carriers)
      startHoming(TOTAL_CARRIERS);
    }
  }

  // 3. Button 46: Stop Motor 4 (Conveyor) / Cancel Homing
  if (checkButton(BTN_STOP_STEP, lastBtn46, debounce46)) {
    Serial.println("Button (46): Motor 4 STOPPING (Ramping down)");
    stopMotorRamp();
    m4State = Motor4State::STOPPED;
    isHoming = false;
    currentCarrierCount = 0;
    m4FwdSpeedIdx = 0;
    m4RevSpeedIdx = 0;
  }

  // 4. Button 47: Motor 4 FORWARD at 25/50/75/100 speed (cycle on press)
  if (checkButton(BTN_STEP_DIR_TRUE, lastBtn47, debounce47)) {
    isHoming = false; // Cancel homing if manual button pressed
    currentCarrierCount = 0;
    if (m4State == Motor4State::FORWARD) {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
    } else {
      m4State = Motor4State::FORWARD;
      m4FwdSpeedIdx = 0;
    }
    setMotorDrive(0, SPEED_LEVELS[m4FwdSpeedIdx]);

    Serial.print("Button (47): Motor 4 FORWARD Target Speed: ");
    Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
    Serial.print("% (PWM: ");
    Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
    Serial.println(")");
  }
}

// Helper to start homing or full rotation
void startHoming(uint8_t carriers) {
  if (isHoming) {
    Serial.println("Homing or Rotation already in progress...");
    return;
  }

  targetCarrierCount = carriers;
  currentCarrierCount = 0;
  lastCarrierDetectTime = millis(); // Ignore sensor edges for carrierEdgeFilterMs after start to prevent retriggering same carrier
  isHoming = true;
  prevHomeSensorDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  uint8_t runSpeed = (carriers > 1) ? MULTI_CARRIER_SPEED : HOMING_SPEED_PWM;

  m4State = Motor4State::FORWARD;
  setMotorDrive(0, runSpeed);

  if (carriers > 1) {
    Serial.println("==================================================");
    Serial.print(">>> LONG PRESS: FULL ROTATION started (Target: ");
    Serial.print(carriers);
    Serial.print(" carriers, Target PWM: ");
    Serial.print(runSpeed);
    Serial.println(", Ramping Up...) <<<");
  } else {
    Serial.print(">>> SHORT PRESS: SET HOME started -> Ramping to HOMING_SPEED_PWM (");
    Serial.print(HOMING_SPEED_PWM);
    Serial.println(") to find home...");
  }
}

// --- HOMING MONITORING LOGIC ---
void home_update() {
  bool currentDetected = photo_sensors[HOME_SENSOR_INDEX].isDetected();

  if (isHoming) {
    // Check if signal transitioned from undetect (false) to detect (true)
    if (!prevHomeSensorDetected && currentDetected) {
      // Trigger count immediately on the first edge. If a 2nd/3rd bounce edge occurs within carrierEdgeFilterMs, ignore it.
      if (millis() - lastCarrierDetectTime >= carrierEdgeFilterMs) {
        lastCarrierDetectTime = millis();
        currentCarrierCount++;

        Serial.print(">>> Carrier detected: ");
        Serial.print(currentCarrierCount);
        Serial.print(" / ");
        Serial.println(targetCarrierCount);

        if (currentCarrierCount >= targetCarrierCount) {
          stopMotorImmediate();
          m4State = Motor4State::STOPPED;
          isHoming = false;

          Serial.println("==================================================");
          if (targetCarrierCount > 1) {
            Serial.print(">>> FULL ROTATION COMPLETE! (All ");
            Serial.print(currentCarrierCount);
            Serial.println(" carriers passed)");
          } else {
            Serial.print(">>> HOME REACHED! Photo [");
            Serial.print(HOME_SENSOR_INDEX);
            Serial.print("] (Pin ");
            Serial.print(photo_pins[HOME_SENSOR_INDEX]);
            Serial.println(") signal changed: UNDETECT -> DETECT");
          }
          Serial.println(">>> Conveyor STOPPED at target position.");
          Serial.println("==================================================");
        } else if (targetCarrierCount > 1 && currentCarrierCount == targetCarrierCount - 1) {
          // Ramp down on approach to last carrier to eliminate inertia
          setMotorSpeed(HOMING_SPEED_PWM);
          Serial.print(">>> Approaching last carrier (");
          Serial.print(targetCarrierCount);
          Serial.print("): Ramping down to HOMING_SPEED_PWM (PWM: ");
          Serial.print(HOMING_SPEED_PWM);
          Serial.println(") to eliminate inertia...");
        }
      } else {
        Serial.print("Ignored 2nd/bounce edge within window (");
        Serial.print(millis() - lastCarrierDetectTime);
        Serial.print(" ms < ");
        Serial.print(carrierEdgeFilterMs);
        Serial.println(" ms)");
      }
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
  motorRunning = true;
  motor4.setDir(dir);
  motor4.setSpeed((uint8_t)motorCurrentSpeed);
  motor4.move();
}

void setMotorSpeed(uint8_t speed) {
  motorTargetSpeed = speed;
  if (!motorRunning) {
    motorRunning = true;
    motor4.move();
  }
}

void stopMotorRamp() {
  motorRunning = false;
  motorTargetSpeed = 0;
}

void stopMotorImmediate() {
  motorRunning = false;
  motorTargetSpeed = 0;
  motorCurrentSpeed = 0.0f;
  motor4.stop();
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
    motorCurrentSpeed -= RAMP_DECEL_PWM;
    if (motorCurrentSpeed < targetPWM) {
      motorCurrentSpeed = targetPWM;
    }
    motor4.setSpeed((uint8_t)motorCurrentSpeed);
  }

  // Once decelerated to 0 when stopped, engage electronic brake
  if (!motorRunning && motorCurrentSpeed <= 0.0f) {
    motor4.stop();
  }
}

// --- OPTIONAL SERIAL INTERACTION ---
void serial_update() {
  if (Serial.available() > 0) {
    char c = Serial.read();
    if (c == 'H' || c == 'h') {
      startHoming(1);
    } else if (c == 'C' || c == 'c') {
      startHoming(TOTAL_CARRIERS);
    } else if (c == '+' || c == '=') {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
      if (m4State == Motor4State::FORWARD && !isHoming) {
        setMotorSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      }
      Serial.print("Forward Speed set to: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.println("%");
    } else if (c == '-' || c == '_') {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 3) % 4;
      if (m4State == Motor4State::FORWARD && !isHoming) {
        setMotorSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
      }
      Serial.print("Forward Speed set to: ");
      Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
      Serial.println("%");
    } else if (c == ']' || c == '}') {
      carrierEdgeFilterMs += 25;
      Serial.print("Edge Filter Window set to: ");
      Serial.print(carrierEdgeFilterMs);
      Serial.println(" ms");
    } else if (c == '[' || c == '{') {
      if (carrierEdgeFilterMs >= 35) carrierEdgeFilterMs -= 25;
      Serial.print("Edge Filter Window set to: ");
      Serial.print(carrierEdgeFilterMs);
      Serial.println(" ms");
    } else if (c == 'F' || c == 'f') {
      isHoming = false;
      currentCarrierCount = 0;
      m4State = Motor4State::FORWARD;
      setMotorDrive(0, SPEED_LEVELS[m4FwdSpeedIdx]);
      Serial.println("Serial: Conveyor FORWARD (Ramping Up)");
    } else if (c == 'B' || c == 'b') {
      isHoming = false;
      currentCarrierCount = 0;
      m4State = Motor4State::REVERSE;
      setMotorDrive(1, SPEED_LEVELS[m4RevSpeedIdx]);
      Serial.println("Serial: Conveyor REVERSE (Ramping Up)");
    } else if (c == 'S' || c == 's') {
      Serial.println("Serial: Conveyor STOPPING (Ramping down)");
      stopMotorRamp();
      m4State = Motor4State::STOPPED;
      isHoming = false;
      currentCarrierCount = 0;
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
