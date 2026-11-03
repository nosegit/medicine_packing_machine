#ifndef TB6600DRIVER_H
#define TB6600DRIVER_H

#include <Arduino.h> // Required to use Arduino functions like digitalWrite, pinMode, etc.

class TB6600Driver {
  private:
    uint8_t dirPin;
    uint8_t pulsePin;
    int8_t enablePin; 
    
    unsigned long previousMicros;
    unsigned long pulseInterval;     // Target setpoint interval (us)
    unsigned long currentInterval;   // Current active interval during ramp-up (us)
    unsigned long startInterval;     // Starting interval (us) - slow start
    unsigned long rampStep;          // Microseconds decremented per step pulse
    
    bool isRunning;
    bool currentDir;
    long currentPosition;

  public:
    // Constructor. ena_pin defaults to -1 if not provided.
    TB6600Driver(uint8_t dir_pin, uint8_t pulse_pin, int8_t ena_pin = -1);

    void begin();
    void setDir(bool forward);
    void setSpeed(unsigned long interval_us);
    void setRamp(unsigned long start_interval_us, unsigned long step_decrement);
    void move();
    void stop();
    void resetPosition();
    long getPosition();
    unsigned long getCurrentInterval() const;
    unsigned long getTargetInterval() const;
    bool isRamping() const;
    void update();
};

#endif
