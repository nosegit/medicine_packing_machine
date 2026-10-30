#include <Arduino.h>
#include "L298NDriver.h"
#include "Blinker.h"

// Define pins (Make sure ENA is connected to a PWM pin like 2-13 on the Mega)
#define ENA_PIN 5  
#define IN1_PIN 6
#define IN2_PIN 7

// Create the motor object
L298NDriver motor(ENA_PIN, IN1_PIN, IN2_PIN);

Blinker blink;

void setup() {
  Serial.begin(115200);

  blink.begin();
  
  // Initialize the motor hardware
  motor.begin();
  
  Serial.println("L298N Simple Test Starting...");
  delay(1000);
}

void loop() {

  // 1. Set Direction 1 (Forward) at half speed
  Serial.println("Direction: 1 (Forward) | Speed: 128");
  motor.setDir(1); 
  motor.setSpeed(128); 
  motor.move();
  delay(3000); // Let it spin for 3 seconds

  // 2. Stop
  Serial.println("Stopping...");
  motor.stop();
  delay(1000); // Rest for 1 second

  // 3. Set Direction 0 (Backward) at max speed
  Serial.println("Direction: 0 (Backward) | Speed: 255");
  motor.setDir(0);
  motor.setSpeed(255);
  motor.move();
  delay(3000); 

  // 4. Change direction instantly while moving (Stress test)
  Serial.println("Instant reverse to Direction 1!");
  motor.setDir(1);
  delay(2000);

  // 5. Stop
  Serial.println("Stopping...");
  motor.stop();
  delay(3000); // Wait 3 seconds before repeating the entire loop
}