#include "L298NDriver.h"

L298NDriver::L298NDriver(uint8_t en, uint8_t in1, uint8_t in2) {
  enPin = en;
  in1Pin = in1;
  in2Pin = in2;
  currentSpeed = 255; 
  currentDir = 1;     // Default to 1 (forward)
  isRunning = false;
}

void L298NDriver::begin() {
  pinMode(enPin, OUTPUT);
  pinMode(in1Pin, OUTPUT);
  pinMode(in2Pin, OUTPUT);
  
  stop(); 
}

void L298NDriver::setSpeed(uint8_t speed) {
  currentSpeed = speed;
  
  // If already moving, update the speed instantly
  if (isRunning) {
    if (currentSpeed == 255) {
      digitalWrite(enPin, HIGH);
    } else if (currentSpeed == 0) {
      digitalWrite(enPin, LOW);
    } else {
      analogWrite(enPin, currentSpeed);
    }
  }
}

void L298NDriver::setDir(uint8_t dir) {
  currentDir = dir;
  
  // If already moving, flip the hardware pins instantly
  if (isRunning) {
    digitalWrite(in1Pin, currentDir == 1 ? HIGH : LOW);
    digitalWrite(in2Pin, currentDir == 1 ? LOW : HIGH);
  }
}

void L298NDriver::move() {
  isRunning = true;
  
  // Set the direction pins (1 = forward, 0 = backward)
  digitalWrite(in1Pin, currentDir == 1 ? HIGH : LOW);
  digitalWrite(in2Pin, currentDir == 1 ? LOW : HIGH);
  
  // Apply power - if 255 (max speed), pin is driven continuously HIGH (100% full VCC rail)
  if (currentSpeed == 255) {
    digitalWrite(enPin, HIGH);
  } else if (currentSpeed == 0) {
    digitalWrite(enPin, LOW);
  } else {
    analogWrite(enPin, currentSpeed);
  }
}

void L298NDriver::stop() {
  isRunning = false;
  
  // Coast / free-wheel: power cut, outputs LOW
  digitalWrite(in1Pin, LOW);
  digitalWrite(in2Pin, LOW);
  digitalWrite(enPin, LOW);
}

void L298NDriver::brake(bool highSide) {
  isRunning = false;
  
  // Active dynamic brake: short motor terminals together while EN is held continuously HIGH
  uint8_t pinState = highSide ? HIGH : LOW;
  digitalWrite(in1Pin, pinState);
  digitalWrite(in2Pin, pinState);
  digitalWrite(enPin, HIGH);
}