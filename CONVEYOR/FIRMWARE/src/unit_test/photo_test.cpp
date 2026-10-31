#include <Arduino.h>
#include "E18Sensor.h"
#include "Blinker.h"


// Create the sensor object on Arduino Mega pin 4
E18Sensor mySensor(31); 
Blinker blink;

void setup() {
  Serial.begin(115200);
  
  blink.begin();


  // Initialize the sensor pin
  mySensor.begin();
}

void loop() {

  blink.update();


  // Check the sensor state
  if (mySensor.isDetected()) {
    Serial.println("Object detected! (Signal is LOW)");
  } else {
    Serial.println("Path clear. (Signal is HIGH)");
  }

  // Small delay just so we don't spam the serial monitor too fast
  delay(100); 
}