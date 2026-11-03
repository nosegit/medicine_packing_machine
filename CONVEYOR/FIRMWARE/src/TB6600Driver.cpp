#include "TB6600Driver.h"

// Constructor
TB6600Driver::TB6600Driver(uint8_t dir_pin, uint8_t pulse_pin, int8_t ena_pin) {
  dirPin = dir_pin;
  pulsePin = pulse_pin;
  enablePin = ena_pin;
  
  previousMicros = 0;
  pulseInterval = 1000;       // Default target setpoint (us)
  startInterval = 3000;       // Default ramp-up starting interval (us, slow start)
  rampStep = 10;              // Default interval decrement per step (us)
  currentInterval = startInterval;
  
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
  if (!isRunning) {
    if (rampStep > 0 && startInterval > pulseInterval) {
      currentInterval = startInterval;
    } else {
      currentInterval = pulseInterval;
    }
  } else {
    // If motor is currently running and the new setpoint is slower than current speed,
    // clamp immediately so we do not exceed the newly requested speed.
    if (currentInterval < pulseInterval) {
      currentInterval = pulseInterval;
    }
  }
}

void TB6600Driver::setRamp(unsigned long start_interval_us, unsigned long step_decrement) {
  startInterval = start_interval_us;
  rampStep = step_decrement;
  if (!isRunning) {
    if (rampStep > 0 && startInterval > pulseInterval) {
      currentInterval = startInterval;
    } else {
      currentInterval = pulseInterval;
    }
  }
}

void TB6600Driver::move() {
  if (!isRunning) {
    // Only reset ramp to start interval when initiating a transition from stopped to moving.
    // This allows safe repeated calls to move() from cooperative state machine loops.
    if (rampStep > 0 && startInterval > pulseInterval) {
      currentInterval = startInterval;
    } else {
      currentInterval = pulseInterval;
    }
    previousMicros = micros();
    isRunning = true;
  }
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

unsigned long TB6600Driver::getCurrentInterval() const {
  return currentInterval;
}

unsigned long TB6600Driver::getTargetInterval() const {
  return pulseInterval;
}

bool TB6600Driver::isRamping() const {
  return isRunning && (currentInterval > pulseInterval);
}

void TB6600Driver::update() {
  if (!isRunning) return;

  unsigned long currentMicros = micros();
  
  if (currentMicros - previousMicros >= currentInterval) {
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

    // Ramp up: decrease interval towards setpoint (pulseInterval) on each step
    if (rampStep > 0 && currentInterval > pulseInterval) {
      if (currentInterval - pulseInterval > rampStep) {
        currentInterval -= rampStep;
      } else {
        currentInterval = pulseInterval;
      }
    }
  }
}
