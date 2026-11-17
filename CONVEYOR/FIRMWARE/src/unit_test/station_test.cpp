#include <Arduino.h>
#include "Blinker.h"
#include "E18Sensor.h"
#include "SerialNode.h"
#include "TB6600Driver.h"
#include "L298NDriver.h"
#include "Station.h"

void task_update();
void print_sensor_status(); 
void button_update(); 

/* Step motor pins */
#define DIR_PIN 14
#define PUL_PIN 2
#define ENA_PIN -1
TB6600Driver step_motor(DIR_PIN, PUL_PIN, ENA_PIN);

/*linear motor pins */
uint8_t linear_motor_en[4] = {3, 4, 5, 6};
uint8_t linear_motor_in1[4] = {22, 24, 26, 28};
uint8_t linear_motor_in2[4] = {23, 25, 27, 29};
L298NDriver linear_motors[4] = {
  L298NDriver(linear_motor_en[0], linear_motor_in1[0], linear_motor_in2[0]),
  L298NDriver(linear_motor_en[1], linear_motor_in1[1], linear_motor_in2[1]),
  L298NDriver(linear_motor_en[2], linear_motor_in1[2], linear_motor_in2[2]),
  L298NDriver(linear_motor_en[3], linear_motor_in1[3], linear_motor_in2[3])
};

/* photo sensor pins */
uint8_t photo_pins[5] = {30, 31, 32, 33, 34}; 
E18Sensor photo_sensors[5] = {
  E18Sensor(photo_pins[0]),
  E18Sensor(photo_pins[1]),
  E18Sensor(photo_pins[2]),
  E18Sensor(photo_pins[3]),
  E18Sensor(photo_pins[4])
};

Station stations[4] = {
  Station(&linear_motors[0], &photo_sensors[0]),
  Station(&linear_motors[1], &photo_sensors[1]),
  Station(&linear_motors[2], &photo_sensors[2]),
  Station(&linear_motors[3], &photo_sensors[3])
};

/* Globals */
Blinker blink;
SerialNode comm;

/* --- BUTTON SETTINGS --- */
#define BTN_STEP_DIR_TRUE  44 // New: Move stepper (Dir True)
#define BTN_TOGGLE_M1      45 // Motor 1 Toggle 
#define BTN_STOP_STEP      46 // Stop stepper
#define BTN_STEP_DIR_FALSE 47 // Move stepper (Dir False)

// Debounce state tracking
bool lastBtn44 = HIGH;
bool lastBtn45 = HIGH;
bool lastBtn46 = HIGH;
bool lastBtn47 = HIGH;

unsigned long debounce44 = 0;
unsigned long debounce45 = 0;
unsigned long debounce46 = 0;
unsigned long debounce47 = 0;

// Tracking Motor 1's manual toggle state
bool m1IsForward = false;
void setup() {
  blink.begin();
  comm.begin(115200);

  // Initialize hardware pins and set speed
  for (int i = 0; i < 4; i++) {
    linear_motors[i].begin();
    linear_motors[i].setSpeed(255); 
  }

  /* stations */
  for(int i = 0; i < 4; i++){
    stations[i].begin();
  }

  /* conveyor */
  for(int i = 0; i < 5; i++){
    photo_sensors[i].begin();
  }
  
  step_motor.begin();
  // step_motor.setSpeed(1000); // 2A 200pulse/rev
  // step_motor.setSpeed(65); // 1.5A 3200pulse/rev
  step_motor.setSpeed(100);   // 1.5A 1600pulse/rev
  step_motor.setDir(false);
  step_motor.stop();
  
  // --- UPDATED: External Pull-ups, so we just use INPUT ---
  pinMode(BTN_TOGGLE_M1, INPUT);
  pinMode(BTN_STOP_STEP, INPUT);
  pinMode(BTN_STEP_DIR_FALSE, INPUT);
  pinMode(BTN_STEP_DIR_TRUE, INPUT);


  Serial.println("Direct Test Ready (External Pull-up Buttons Active).");
  Serial.println("O0-O3: Open Station flow  | C0-C3: Close Station flow");
  Serial.println("F0-F3: Manual Fwd Motor   | B0-B3: Manual Bwd Motor | X0-X3: Stop Motor");
  Serial.println("M1: Move Stepper          | M0: Stop Stepper");
  Serial.println("R0: Read all photo sensors");
}

void loop() {
  blink.update();
  comm.update();
  step_motor.update();
  
  for(int i = 0; i < 4; i++){
    stations[i].update();
  }

  task_update();
  button_update(); 
}

// --- BUTTON DEBOUNCE LOGIC ---
bool checkButton(uint8_t pin, bool &lastState, unsigned long &lastTime) {
  bool reading = digitalRead(pin);
  bool isPressed = false;
  
  // If state changed and 50ms have passed since the last change
  if (reading != lastState && (millis() - lastTime > 50)) {
    if (reading == LOW) { // Still LOW because of the external pull-up circuit
      isPressed = true;
    }
    lastState = reading;
    lastTime = millis();
  }
  return isPressed;
}

void button_update() {
  // 1. Button 44: Stepper DIR TRUE & Move
  if (checkButton(BTN_STEP_DIR_TRUE, lastBtn44, debounce44)) {
    Serial.println("Button (44): Stepper DIR TRUE + MOVE");
    step_motor.setDir(true);
    step_motor.move();
  }

  // 2. Button 45: Toggle Motor 1 Forward / Backward
  if (checkButton(BTN_TOGGLE_M1, lastBtn45, debounce45)) {
    if (m1IsForward) {
      Serial.println("Button (45): Motor 1 BACKWARD");
      linear_motors[1].setDir(0);
      linear_motors[1].move();
      m1IsForward = false;
    } else {
      Serial.println("Button (45): Motor 1 FORWARD");
      linear_motors[1].setDir(1);
      linear_motors[1].move();
      m1IsForward = true;
    }
  }

  // 3. Button 46: Stop Stepper
  if (checkButton(BTN_STOP_STEP, lastBtn46, debounce46)) {
    Serial.println("Button (46): Stepper STOPPED");
    step_motor.stop();
  }

  // 4. Button 47: Stepper DIR FALSE & Move
  if (checkButton(BTN_STEP_DIR_FALSE, lastBtn47, debounce47)) {
    Serial.println("Button (47): Stepper DIR FALSE + MOVE");
    step_motor.setDir(false);
    step_motor.move();
  }
}
// ----------------------------------

void task_update() {
  if(!comm.hasNewCommand()) return;

  char func = comm.getCommand();
  long value = comm.getValue();

  switch(func) {
    case 'O': 
      if (value >= 0 && value < 4) {
        Serial.print("Testing: Opening Station "); Serial.println(value);
        stations[value].Open(); 
      }
      break;
    case 'C': 
      if (value >= 0 && value < 4) {
        Serial.print("Testing: Closing Station "); Serial.println(value);
        stations[value].Close(); 
      }
      break;
    case 'F': 
      if (value >= 0 && value < 4) {
        Serial.print("Testing: Motor "); Serial.print(value); Serial.println(" FORWARD");
        linear_motors[value].setDir(1);
        linear_motors[value].move();
      }
      break;
    case 'B': 
      if (value >= 0 && value < 4) {
        Serial.print("Testing: Motor "); Serial.print(value); Serial.println(" BACKWARD");
        linear_motors[value].setDir(0);
        linear_motors[value].move();
      }
      break;
    case 'X': 
      if (value >= 0 && value < 4) {
        Serial.print("Testing: Motor "); Serial.print(value); Serial.println(" STOPPED");
        linear_motors[value].stop();
      }
      break;
    case 'M': 
      if (value == 1) {
        Serial.println("Testing: Conveyor Stepper ON");
        step_motor.move();
      } 
      else if (value == 0) {
        Serial.println("Testing: Conveyor Stepper OFF");
        step_motor.stop();
      }
      break;
    case 'R': 
      print_sensor_status();
      break;
    default:
      Serial.println("Unknown command.");
      break;
  }
  
  comm.clearCommand();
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
      Serial.println("BLOCKED");
    } else {
      Serial.println("CLEAR");
    }
  }
  Serial.println("---------------------------");
}