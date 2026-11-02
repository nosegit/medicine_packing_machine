#include "TB6600Driver.h"

// Constructor
TB6600Driver::TB6600Driver(uint8_t dir_pin, uint8_t pulse_pin, int8_t ena_pin) {
  dirPin = dir_pin;
  pulsePin = pulse_pin;
  enablePin = ena_pin;
  
  previousMicros = 0;
  pulseInterval = 1000; // Default speed
  isRunning = false;
  currentDir = true;
  currentPosition = 0;
}

void TB6600Driver::begin() {
  pinMode(dirPin, OUTPUT);
  pinMode(pulsePin, OUTPUT);
  
  if (enablePin >= 0) {
    pinMode(enablePin, OUTPUT);
    digitalWrite(enablePin, LOW); // LOW usually means enabled for TB6600
  }
  
  setDir(true);
}

void TB6600Driver::setDir(bool forward) {
  currentDir = forward;
  digitalWrite(dirPin, currentDir ? HIGH : LOW);
}

void TB6600Driver::setSpeed(unsigned long interval_us) {
  pulseInterval = interval_us;
}

void TB6600Driver::move() {
  isRunning = true;
}

void TB6600Driver::stop() {
  isRunning = false;
}

void TB6600Driver::resetPosition() {
  currentPosition = 0;
}

long TB6600Driver::getPosition() {
  return currentPosition;
}

void TB6600Driver::update() {
  if (!isRunning) return;

  unsigned long currentMicros = micros();
  
  if (currentMicros - previousMicros >= pulseInterval) {
    previousMicros = currentMicros;
    
    // Send step pulse
    digitalWrite(pulsePin, HIGH);
    
    // TB6600 minimum pulse width is ~2.2us. 10us ensures reliability.
    delayMicroseconds(10); 
    
    digitalWrite(pulsePin, LOW);

    // Track position
    if (currentDir) {
      currentPosition++;
    } else {
      currentPosition--;
    }
  }
}