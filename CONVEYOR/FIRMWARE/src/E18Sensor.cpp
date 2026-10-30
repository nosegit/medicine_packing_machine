#include "E18Sensor.h"

E18Sensor::E18Sensor(uint8_t pin) {
  signalPin = pin;
}

void E18Sensor::begin() {
  // Using INPUT_PULLUP is best practice for NPN-type sensors 
  // to prevent floating pins when the sensor is disconnected.
  pinMode(signalPin, INPUT_PULLUP);
}

bool E18Sensor::isDetected() {
  // E18-D80NK pulls the signal pin LOW when an object is detected.
  // We return true if it is LOW, and false if it is HIGH.
  return (digitalRead(signalPin) == LOW);
}