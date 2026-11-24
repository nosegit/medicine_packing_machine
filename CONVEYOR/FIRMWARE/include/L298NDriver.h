#ifndef L298NDRIVER_H
#define L298NDRIVER_H

#include <Arduino.h>

class L298NDriver {
  private:
    uint8_t enPin;  
    uint8_t in1Pin; 
    uint8_t in2Pin; 
    uint8_t currentSpeed; // 0 to 255
    uint8_t currentDir;   // 1 = forward, 0 = backward
    bool isRunning;       // Tracks if the motor is currently active

  public:
    L298NDriver(uint8_t en, uint8_t in1, uint8_t in2);

    void begin();
    
    // Config commands
    void setSpeed(uint8_t speed);
    void setDir(uint8_t dir); // Now takes uint8_t (1 or 0)
    
    // Action commands
    void move();
    void stop();
    void brake(bool highSide = false); // Active dynamic brake: EN=HIGH, both IN1/IN2 LOW (false) or HIGH (true)
    void brakeLow()  { brake(false); }
    void brakeHigh() { brake(true);  }
};

#endif