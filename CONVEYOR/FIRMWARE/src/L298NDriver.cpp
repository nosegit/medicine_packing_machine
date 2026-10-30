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
    analogWrite(enPin, currentSpeed);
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
  
  // Apply power
  analogWrite(enPin, currentSpeed);
}

void L298NDriver::stop() {
  isRunning = false;
  
  // Electronic brake
  digitalWrite(in1Pin, LOW);
  digitalWrite(in2Pin, LOW);
  analogWrite(enPin, 0);
}