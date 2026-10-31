#include <Arduino.h>
#include "Blinker.h"
#include "E18Sensor.h"
#include "SerialNode.h"
#include "TB6600Driver.h"
#include "L298NDriver.h"
#include "Station.h"

void task_update();
void print_sensor_status(); 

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
  
  step_motor.setDir(false);
  step_motor.begin();
  step_motor.stop();
  
  Serial.println("Direct Test Ready.");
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
}

void task_update() {
  if(!comm.hasNewCommand()) return;

  char func = comm.getCommand();
  long value = comm.getValue();

  switch(func) {
    
    // --- STATION FLOW COMMANDS ---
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

    // --- MANUAL MOTOR COMMANDS ---
    case 'F': // Forward
      if (value >= 0 && value < 4) {
        Serial.print("Testing: Motor "); Serial.print(value); Serial.println(" FORWARD");
        linear_motors[value].setDir(1);
        linear_motors[value].move();
      }
      break;

    case 'B': // Backward
      if (value >= 0 && value < 4) {
        Serial.print("Testing: Motor "); Serial.print(value); Serial.println(" BACKWARD");
        linear_motors[value].setDir(0);
        linear_motors[value].move();
      }
      break;

    case 'X': // Stop
      if (value >= 0 && value < 4) {
        Serial.print("Testing: Motor "); Serial.print(value); Serial.println(" STOPPED");
        linear_motors[value].stop();
      }
      break;

    // --- STEPPER COMMANDS ---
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
      
    // --- SENSOR COMMANDS ---
    case 'R': 
      print_sensor_status();
      break;

    default:
      Serial.println("Unknown command.");
      break;
  }
  
  comm.clearCommand();
}

// --- PRINT SENSOR STATUS ---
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