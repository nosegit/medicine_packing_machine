#include <Arduino.h>
#include "TB6600Driver.h"
#include "Blinker.h"

// Define pins
#define DIR_PIN 14
#define PUL_PIN 2
#define ENA_PIN -1  // Set to -1 if you aren't using the Enable pin

// Create the motor object
TB6600Driver motor(DIR_PIN, PUL_PIN, ENA_PIN);
Blinker blink;


void setup() {
  
  Serial.begin(115200); 

  blink.begin();

  
  // Initialize the motor hardware
  motor.begin();
  
  // Configure and start
  motor.setDir(false);      // true = forward, false = reverse
  motor.setSpeed(800);     // 800 microseconds between steps
  motor.move();            // Enable movement
}

void loop() {

  blink.update();


  // 1. Keep the motor updating as fast as possible
  motor.update();

}
