#ifndef BLINKER_H
#define BLINKER_H

#include <Arduino.h>

class Blinker {
  private:
    unsigned long previousMillis;
    unsigned long blinkInterval;
    bool ledState;

  public:
    // Constructor (Defaults to 500ms if you don't specify)
    Blinker(unsigned long interval = 500) {
      blinkInterval = interval;
      previousMillis = 0;
      ledState = LOW;
    }

    void begin() {
      pinMode(LED_BUILTIN, OUTPUT);
      digitalWrite(LED_BUILTIN, ledState);
    }

    // Non-blocking update function
    void update() {
      unsigned long currentMillis = millis();
      
      if (currentMillis - previousMillis >= blinkInterval) {
        previousMillis = currentMillis;
        
        // Toggle the LED state
        ledState = !ledState; 
        digitalWrite(LED_BUILTIN, ledState);
      }
    }
};

#endif