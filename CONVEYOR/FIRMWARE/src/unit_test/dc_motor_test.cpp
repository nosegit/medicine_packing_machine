#include <Arduino.h>
#include "L298NDriver.h"

// --- HARDWARE PINS ---
uint8_t linear_motor_en[4] = {3, 4, 5, 6};
uint8_t linear_motor_in1[4] = {22, 24, 26, 28};
uint8_t linear_motor_in2[4] = {23, 25, 27, 29};

// --- OBJECT ARRAY ---
L298NDriver linear_motors[4] = {
  L298NDriver(linear_motor_en[0], linear_motor_in1[0], linear_motor_in2[0]),
  L298NDriver(linear_motor_en[1], linear_motor_in1[1], linear_motor_in2[1]),
  L298NDriver(linear_motor_en[2], linear_motor_in1[2], linear_motor_in2[2]),
  L298NDriver(linear_motor_en[3], linear_motor_in1[3], linear_motor_in2[3])
};

void setup() {
  Serial.begin(115200);
  
  Serial.println("Initializing 4x Linear Motors...");
  
  for (int i = 0; i < 4; i++) {
    linear_motors[i].begin();
    linear_motors[i].setSpeed(255); // Max speed
  }
  
  Serial.println("Ready. Starting ALL motors at once...");
  delay(2000); 
}

void loop() {
  // 1. EXTEND ALL MOTORS
  Serial.println("ALL MOTORS: Extending (Dir 1)...");
  for (int i = 0; i < 4; i++) {
    linear_motors[i].setDir(1);
    linear_motors[i].move();
  }
  delay(3000); // Let them all move together for 3 seconds

  // 2. STOP ALL MOTORS
  Serial.println("ALL MOTORS: Stopping...");
  for (int i = 0; i < 4; i++) {
    linear_motors[i].stop();
  }
  delay(1000); // Rest for 1 second

  // 3. RETRACT ALL MOTORS
  Serial.println("ALL MOTORS: Retracting (Dir 0)...");
  for (int i = 0; i < 4; i++) {
    linear_motors[i].setDir(0);
    linear_motors[i].move();
  }
  delay(3000); // Let them all retract together for 3 seconds

  // 4. STOP ALL MOTORS
  Serial.println("ALL MOTORS: Stopping...");
  for (int i = 0; i < 4; i++) {
    linear_motors[i].stop();
  }
  
  Serial.println("Cycle complete. Restarting in 2 seconds...");
  Serial.println("----------------------------------------");
  delay(2000); 
}