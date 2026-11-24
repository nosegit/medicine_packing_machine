#ifndef IBT2DRIVER_H
#define IBT2DRIVER_H

#include <Arduino.h>

class IBT2Driver {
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
    uint8_t rPwmPin;
    uint8_t lPwmPin;
    uint8_t rEnPin;
    uint8_t lEnPin;

    uint8_t targetSpeed;      // Target PWM (0 - 255)
    float   currentSpeed;     // Current ramping PWM (0.0 - 255.0)
    uint8_t currentDir;       // Active direction (0 = Forward, 1 = Reverse)
    uint8_t targetDir;        // Commanded direction
    bool    invertDir;        // Hardware direction swap flag

    MotorState state;         // Motor operational state
    bool    isBraking;        // True if deceleration leads to dynamic braking

    // Ramp timing and rates
    unsigned long rampIntervalMs;
    float         accelRate;       // PWM units added per rampIntervalMs
    float         decelRate;       // PWM units subtracted per rampIntervalMs (normal stop)
    float         fastDecelRate;   // PWM units subtracted per rampIntervalMs (fast stop/brake)
    float         activeDecelRate; // Deceleration rate currently in effect
    unsigned long lastRampTime;

    // Software PWM for non-timer pins (such as pins 20 and 21 on Arduino Mega 2560)
    bool          useSoftPwmR;
    bool          useSoftPwmL;
    unsigned long softPwmPeriodUs;
    unsigned long softPwmCycleStartUs;

    void applyOutputs();
    void writePwm(uint8_t pin, uint8_t val, bool isRight);

  public:
    // Constructor: pins for RPWM, LPWM, R_EN, L_EN
    IBT2Driver(uint8_t r_pwm, uint8_t l_pwm, uint8_t r_en, uint8_t l_en);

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
    void move();                                // Start/continue motion using current settings
    void move(uint8_t dir, uint8_t speed);      // Move with specific dir and speed
    void forward(uint8_t speed);                // Move forward with ramp
    void reverse(uint8_t speed);                // Move reverse with ramp

    // Stop and Brake commands
    void stop(bool fast = false);               // Ramp down to 0, then coast (EN=LOW)
    void brake(bool fast = true);               // Fast ramp down to 0, then active dynamic brake (EN=HIGH, PWM=0)
    void brakeLow()  { brake(true); }
    void brakeHigh() { brake(true); }
    void stopImmediate();                       // Immediate stop without ramp
    void brakeImmediate();                      // Immediate dynamic brake without ramp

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

#endif // IBT2DRIVER_H
