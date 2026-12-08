#ifndef MDD20ADRIVER_H
#define MDD20ADRIVER_H

#include <Arduino.h>

/**
 * Non-blocking driver for Cytron MDD20A dual-channel DC motor driver
 * (Sign-Magnitude PWM + DIR interface per channel).
 * API-compatible drop-in replacement for IBT2Driver.
 */
class MDD20ADriver {
  public:
    enum class MotorState {
      STOPPED,
      FORWARD,
      REVERSE,
      BRAKING
    };

    static const uint8_t DIR_FORWARD = 0;
    static const uint8_t DIR_REVERSE = 1;

  private:
    uint8_t pwmPin;
    uint8_t dirPin;

    uint8_t targetSpeed;      // Target PWM (0 - 255)
    float   currentSpeed;     // Current ramping PWM (0.0 - 255.0)
    uint8_t currentDir;       // Active direction (0 = Forward, 1 = Reverse)
    uint8_t targetDir;        // Commanded direction
    bool    invertDir;        // Hardware direction swap flag

    MotorState state;         // Motor operational state
    bool    isBraking;        // True if deceleration leads to braking state

    // Ramp timing and rates
    unsigned long rampIntervalMs;
    float         accelRate;       // PWM units added per rampIntervalMs
    float         decelRate;       // PWM units subtracted per rampIntervalMs (normal stop)
    float         fastDecelRate;   // PWM units subtracted per rampIntervalMs (fast stop/brake)
    float         activeDecelRate; // Deceleration rate currently in effect
    unsigned long lastRampTime;

    // Software PWM fallback for non-timer pins
    bool          useSoftPwm;
    unsigned long softPwmPeriodUs;
    unsigned long softPwmCycleStartUs;

    void applyOutputs();
    void writePwm(uint8_t val);

  public:
    // Constructor: PWM and DIR pins for one MDD20A channel
    MDD20ADriver(uint8_t pwm_pin, uint8_t dir_pin);

    void begin();

    // Ramp configuration
    void setRampInterval(unsigned long intervalMs);
    void setRampRates(float accel, float decel, float fastDecel);
    void setAccelRate(float accel);
    void setDecelRate(float decel);
    void setFastDecelRate(float fastDecel);
    void setSoftPwmPeriodUs(unsigned long periodUs);
    void setInvertDir(bool invert);

    // Direction and Speed configuration
    void setSpeed(uint8_t speed);
    void setDir(uint8_t dir); // 0 = Forward, 1 = Reverse

    // Motion commands
    void move();                           // Start/continue motion using current settings
    void move(uint8_t dir, uint8_t speed); // Move with specific dir and speed
    void forward(uint8_t speed);           // Move forward with ramp
    void reverse(uint8_t speed);           // Move reverse with ramp

    // Stop and Brake commands (PWM = 0 stops/brakes channel on MDD20A)
    void stop(bool fast = false);          // Ramp down to 0, then STOPPED
    void brake(bool fast = true);          // Fast ramp down to 0, then BRAKING
    void brakeLow()  { brake(true); }
    void brakeHigh() { brake(true); }
    void stopImmediate();                  // Immediate stop without ramp
    void brakeImmediate();                 // Immediate brake without ramp

    // Non-blocking update loop: call continuously in loop()
    void update();

    // Query states
    uint8_t    getTargetSpeed() const { return targetSpeed; }
    uint8_t    getCurrentSpeed() const { return (uint8_t)(currentSpeed + 0.5f); }
    float      getCurrentSpeedFloat() const { return currentSpeed; }
    uint8_t    getDir() const { return currentDir; }
    MotorState getState() const { return state; }
    bool       isRunning() const { return state == MotorState::FORWARD || state == MotorState::REVERSE; }
    bool       isRamping() const { return (state != MotorState::STOPPED) && ((uint8_t)(currentSpeed + 0.5f) != targetSpeed); }
    bool       isBraked() const { return state == MotorState::BRAKING && (currentSpeed <= 0.01f); }
};

#endif // MDD20ADRIVER_H
