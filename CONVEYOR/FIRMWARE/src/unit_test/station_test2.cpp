#include <Arduino.h>
#include "Blinker.h"
#include "L298NDriver.h"

/* Blinker Heartbeat */
Blinker blink;

/*
 * Linear Motor Pins (Same pins as station_test.cpp)
 * Motor 1 (Station 1): EN 4, IN1 24, IN2 25
 * Motor 4 (Station 3): EN 6, IN1 28, IN2 29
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
 * Button Pins (Same pins as station_test.cpp)
 */
#define BTN_STEP_DIR_TRUE  44 // Button 44: Motor 4 Forward (speed cycle)
#define BTN_TOGGLE_M1      45 // Button 45: Motor 1 Toggle UP / DOWN
#define BTN_STOP_STEP      46 // Button 46: Motor 4 Stop
#define BTN_STEP_DIR_FALSE 47 // Button 47: Motor 4 Reverse (speed cycle)

// Debounce state tracking
bool lastBtn44 = HIGH;
bool lastBtn45 = HIGH;
bool lastBtn46 = HIGH;
bool lastBtn47 = HIGH;

unsigned long debounce44 = 0;
unsigned long debounce45 = 0;
unsigned long debounce46 = 0;
unsigned long debounce47 = 0;

// Motor 1 state
bool m1IsForward = false;

// Speed cycle for Motor 4: 25%, 50%, 75%, 100%
const uint8_t SPEED_LEVELS[4]  = {64, 128, 191, 255};
const uint8_t SPEED_PERCENT[4] = {25,  50,  75, 100};

enum class Motor4State {
  STOPPED,
  FORWARD,
  REVERSE
};

Motor4State m4State = Motor4State::STOPPED;
uint8_t m4FwdSpeedIdx = 0;
uint8_t m4RevSpeedIdx = 0;

bool checkButton(uint8_t pin, bool &lastState, unsigned long &lastTime);
void button_update();

void setup() {
  blink.begin();
  Serial.begin(115200);

  // Initialize motors
  motor1.begin();
  motor1.setSpeed(255);

  motor4.begin();
  motor4.setSpeed(SPEED_LEVELS[0]);

  // Configure button inputs (external pull-up circuits)
  pinMode(BTN_STEP_DIR_TRUE, INPUT);
  pinMode(BTN_TOGGLE_M1, INPUT);
  pinMode(BTN_STOP_STEP, INPUT);
  pinMode(BTN_STEP_DIR_FALSE, INPUT);

  Serial.println("=== Station Test 2 (Motor 1 & Motor 4 Control Ready) ===");
  Serial.println("Btn 44 (btn_step_dir_true):  Motor 4 FORWARD (Cycle 25% / 50% / 75% / 100%)");
  Serial.println("Btn 45 (btn_toggle_m1):      Motor 1 Toggle UP / DOWN");
  Serial.println("Btn 46 (btn_stop_step):      Motor 4 STOP");
  Serial.println("Btn 47 (btn_step_dir_false): Motor 4 REVERSE (Cycle 25% / 50% / 75% / 100%)");
}

void loop() {
  blink.update();
  button_update();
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
  // 1. Button 44: Motor 4 FORWARD at 25/50/75/100 speed (cycle on press)
  if (checkButton(BTN_STEP_DIR_TRUE, lastBtn44, debounce44)) {
    if (m4State == Motor4State::FORWARD) {
      m4FwdSpeedIdx = (m4FwdSpeedIdx + 1) % 4;
    } else {
      m4State = Motor4State::FORWARD;
      m4FwdSpeedIdx = 0;
    }
    motor4.setDir(0);
    motor4.setSpeed(SPEED_LEVELS[m4FwdSpeedIdx]);
    motor4.move();

    Serial.print("Button (44): Motor 4 FORWARD Speed: ");
    Serial.print(SPEED_PERCENT[m4FwdSpeedIdx]);
    Serial.print("% (PWM: ");
    Serial.print(SPEED_LEVELS[m4FwdSpeedIdx]);
    Serial.println(")");
  }

  // 2. Button 45: Toggle Motor 1 Forward / Backward (Up / Down)
  if (checkButton(BTN_TOGGLE_M1, lastBtn45, debounce45)) {
    if (m1IsForward) {
      Serial.println("Button (45): Motor 1 BACKWARD / DOWN");
      motor1.setDir(0);
      motor1.move();
      m1IsForward = false;
    } else {
      Serial.println("Button (45): Motor 1 FORWARD / UP");
      motor1.setDir(1);
      motor1.move();
      m1IsForward = true;
    }
  }

  // 3. Button 46: Stop Motor 4
  if (checkButton(BTN_STOP_STEP, lastBtn46, debounce46)) {
    Serial.println("Button (46): Motor 4 STOPPED");
    motor4.stop();
    m4State = Motor4State::STOPPED;
    m4FwdSpeedIdx = 0;
    m4RevSpeedIdx = 0;
  }

  // 4. Button 47: Motor 4 REVERSE at 25/50/75/100 speed (cycle on press)
  if (checkButton(BTN_STEP_DIR_FALSE, lastBtn47, debounce47)) {
    if (m4State == Motor4State::REVERSE) {
      m4RevSpeedIdx = (m4RevSpeedIdx + 1) % 4;
    } else {
      m4State = Motor4State::REVERSE;
      m4RevSpeedIdx = 0;
    }
    motor4.setDir(1);
    motor4.setSpeed(SPEED_LEVELS[m4RevSpeedIdx]);
    motor4.move();

    Serial.print("Button (47): Motor 4 REVERSE Speed: ");
    Serial.print(SPEED_PERCENT[m4RevSpeedIdx]);
    Serial.print("% (PWM: ");
    Serial.print(SPEED_LEVELS[m4RevSpeedIdx]);
    Serial.println(")");
  }
}
