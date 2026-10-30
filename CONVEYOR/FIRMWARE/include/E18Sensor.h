#ifndef E18SENSOR_H
#define E18SENSOR_H

#include <Arduino.h>

class E18Sensor {
  private:
    uint8_t signalPin;

  public:
    // Constructor
    E18Sensor(uint8_t pin);

    // Call once in setup()
    void begin();

    // Returns true if an object is detected, false if clear
    bool isDetected();
};

#endif