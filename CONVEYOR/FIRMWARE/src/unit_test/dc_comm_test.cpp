#include <Arduino.h>
#include "L298NDriver.h"
#include "SerialNode.h"

/* Linear motor pins */
uint8_t linear_motor_en[4] = {3, 4, 5, 6};
uint8_t linear_motor_in1[4] = {22, 24, 26, 28};
uint8_t linear_motor_in2[4] = {23, 25, 27, 29};

/* Object Array */
L298NDriver linear_motors[4] = {
  L298NDriver(linear_motor_en[0], linear_motor_in1[0], linear_motor_in2[0]),
  L298NDriver(linear_motor_en[1], linear_motor_in1[1], linear_motor_in2[1]),
  L298NDriver(linear_motor_en[2], linear_motor_in1[2], linear_motor_in2[2]),
  L298NDriver(linear_motor_en[3], linear_motor_in1[3], linear_motor_in2[3])
};

/* Serial Communication */
SerialNode comm;

void setup() {
  // Initialize communication
  comm.begin(115200);
  
  Serial.println("Initializing 4x Linear Motors...");
  
  // Initialize hardware pins and set speed
  for (int i = 0; i < 4; i++) {
    linear_motors[i].begin();
    linear_motors[i].setSpeed(255); 
  }
  
  Serial.println("Isolated DC Motor + Serial Test Ready.");
  Serial.println("Commands:");
  Serial.println("  F0 to F3 : Move Motor Forward");
  Serial.println("  B0 to B3 : Move Motor Backward");
  Serial.println("  X0 to X3 : Stop Motor");
  Serial.println("--------------------------------------");
}

void loop() {
  // Constantly check for new serial data
  comm.update();

  // If a full command (like "F0") was received and parsed
  if (comm.hasNewCommand()) {
    char cmd = comm.getCommand();
    long val = comm.getValue();

    // Safety check: ensure they asked for motor 0, 1, 2, or 3
    if (val >= 0 && val < 4) {
      
      switch (cmd) {
        case 'F':
          Serial.print("Motor "); Serial.print(val); Serial.println(" -> FORWARD");
          linear_motors[val].setDir(1);
          linear_motors[val].move();
          break;
          
        case 'B':
          Serial.print("Motor "); Serial.print(val); Serial.println(" -> BACKWARD");
          linear_motors[val].setDir(0);
          linear_motors[val].move();
          break;
          
        case 'X':
          Serial.print("Motor "); Serial.print(val); Serial.println(" -> STOPPED");
          linear_motors[val].stop();
          break;
          
        default:
          Serial.println("Error: Unknown Command Letter.");
          break;
      }
      
    } else {
      Serial.println("Error: Motor index must be between 0 and 3.");
    }

    // Flag the command as processed so we can read the next one
    comm.clearCommand();
  }
}