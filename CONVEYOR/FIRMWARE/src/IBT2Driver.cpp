#include "IBT2Driver.h"

IBT2Driver::IBT2Driver(uint8_t r_pwm, uint8_t l_pwm, uint8_t r_en, uint8_t l_en) {
  rPwmPin = r_pwm;
  lPwmPin = l_pwm;
  rEnPin = r_en;
  lEnPin = l_en;

  targetSpeed = 255;
  currentSpeed = 0.0f;
  currentDir = DIR_FORWARD;
  targetDir = DIR_FORWARD;
  invertDir = false;

  state = MotorState::STOPPED;
  isBraking = false;

  // Defaults: 10ms ramp interval
  // accelRate = 10.0f (~250ms ramp up 0->255 to eliminate inrush current spike)
  // decelRate = 15.0f (~170ms normal stop ramp-down)
  // fastDecelRate = 35.0f (~70ms fast ramp-down to eliminate back-EMF spike on sensor stop)
  rampIntervalMs = 10;
  accelRate = 10.0f;
  decelRate = 15.0f;
  fastDecelRate = 35.0f;
  activeDecelRate = decelRate;
  lastRampTime = 0;

  useSoftPwmR = false;
  useSoftPwmL = false;
  softPwmPeriodUs = 4000; // 250 Hz software PWM
  softPwmCycleStartUs = 0;
}

void IBT2Driver::begin() {
  pinMode(rPwmPin, OUTPUT);
  pinMode(lPwmPin, OUTPUT);
  pinMode(rEnPin, OUTPUT);
  pinMode(lEnPin, OUTPUT);

  // R_EN and L_EN must be driven HIGH (+5V) to enable the BTS7960 half-bridges
  digitalWrite(rEnPin, HIGH);
  digitalWrite(lEnPin, HIGH);

  // Detect whether hardware PWM is supported on these pins
  useSoftPwmR = (digitalPinToTimer(rPwmPin) == NOT_ON_TIMER);
  useSoftPwmL = (digitalPinToTimer(lPwmPin) == NOT_ON_TIMER);

  stopImmediate();
}

void IBT2Driver::setRampInterval(unsigned long intervalMs) {
  rampIntervalMs = (intervalMs > 0) ? intervalMs : 1;
}

void IBT2Driver::setRampRates(float accel, float decel, float fastDecel) {
  if (accel > 0.0f) accelRate = accel;
  if (decel > 0.0f) decelRate = decel;
  if (fastDecel > 0.0f) fastDecelRate = fastDecel;
}

void IBT2Driver::setAccelRate(float accel) {
  if (accel > 0.0f) accelRate = accel;
}

void IBT2Driver::setDecelRate(float decel) {
  if (decel > 0.0f) decelRate = decel;
}

void IBT2Driver::setFastDecelRate(float fastDecel) {
  if (fastDecel > 0.0f) fastDecelRate = fastDecel;
}

void IBT2Driver::setSoftPwmPeriodUs(unsigned long periodUs) {
  if (periodUs >= 500) softPwmPeriodUs = periodUs;
}

void IBT2Driver::setInvertDir(bool invert) {
  invertDir = invert;
}

void IBT2Driver::setSpeed(uint8_t speed) {
  targetSpeed = speed;
  if (state == MotorState::FORWARD || state == MotorState::REVERSE) {
    if (currentSpeed > targetSpeed) {
      activeDecelRate = decelRate;
    }
  }
}

void IBT2Driver::setDir(uint8_t dir) {
  targetDir = (dir == 0) ? DIR_FORWARD : DIR_REVERSE;
  // If motor is currently stopped or idle, apply direction change immediately
  if (state == MotorState::STOPPED || state == MotorState::BRAKING || currentSpeed <= 0.01f) {
    currentDir = targetDir;
  }
}

void IBT2Driver::move() {
  isBraking = false;
  if (targetDir == DIR_FORWARD) {
    state = MotorState::FORWARD;
  } else {
    state = MotorState::REVERSE;
  }
}

void IBT2Driver::move(uint8_t dir, uint8_t speed) {
  setDir(dir);
  setSpeed(speed);
  move();
}

void IBT2Driver::forward(uint8_t speed) {
  move(DIR_FORWARD, speed);
}

void IBT2Driver::reverse(uint8_t speed) {
  move(DIR_REVERSE, speed);
}

void IBT2Driver::stop(bool fast) {
  targetSpeed = 0;
  isBraking = false;
  activeDecelRate = fast ? fastDecelRate : decelRate;
}

void IBT2Driver::brake(bool fast) {
  targetSpeed = 0;
  isBraking = true;
  activeDecelRate = fast ? fastDecelRate : decelRate;
}

void IBT2Driver::stopImmediate() {
  state = MotorState::STOPPED;
  targetSpeed = 0;
  currentSpeed = 0.0f;
  isBraking = false;
  writePwm(rPwmPin, 0, true);
  writePwm(lPwmPin, 0, false);
  digitalWrite(rEnPin, HIGH);
  digitalWrite(lEnPin, HIGH);
}

void IBT2Driver::brakeImmediate() {
  state = MotorState::BRAKING;
  targetSpeed = 0;
  currentSpeed = 0.0f;
  isBraking = true;
  writePwm(rPwmPin, 0, true);
  writePwm(lPwmPin, 0, false);
  digitalWrite(rEnPin, HIGH);
  digitalWrite(lEnPin, HIGH);
}

void IBT2Driver::writePwm(uint8_t pin, uint8_t val, bool isRight) {
  bool useSoft = isRight ? useSoftPwmR : useSoftPwmL;

  if (!useSoft) {
    analogWrite(pin, val);
    return;
  }

  // Non-blocking software PWM for non-timer pins (pins 20 & 21 on Mega 2560)
  if (val == 0) {
    digitalWrite(pin, LOW);
  } else if (val == 255) {
    digitalWrite(pin, HIGH);
  } else {
    unsigned long nowUs = micros();
    unsigned long elapsedUs = nowUs - softPwmCycleStartUs;
    if (elapsedUs >= softPwmPeriodUs) {
      softPwmCycleStartUs = nowUs;
      elapsedUs = 0;
    }
    unsigned long onTimeUs = ((unsigned long)val * softPwmPeriodUs) / 255UL;
    digitalWrite(pin, (elapsedUs < onTimeUs) ? HIGH : LOW);
  }
}

void IBT2Driver::applyOutputs() {
  uint8_t outPwm = (uint8_t)(currentSpeed + 0.5f);

  // Both R_EN and L_EN must remain continuously HIGH (+5V) to enable the BTS7960 half-bridges
  digitalWrite(rEnPin, HIGH);
  digitalWrite(lEnPin, HIGH);

  if (state == MotorState::STOPPED || state == MotorState::BRAKING) {
    writePwm(rPwmPin, 0, true);
    writePwm(lPwmPin, 0, false);
  } else {
    // Actively running or ramping
    uint8_t effectiveDir = invertDir ? (1 - currentDir) : currentDir;
    if (effectiveDir == DIR_FORWARD) {
      writePwm(rPwmPin, outPwm, true);
      writePwm(lPwmPin, 0, false);
    } else {
      writePwm(rPwmPin, 0, true);
      writePwm(lPwmPin, outPwm, false);
    }
  }
}

void IBT2Driver::update() {
  unsigned long now = millis();

  // 1. Ramp calculation at rampIntervalMs rate
  if (now - lastRampTime >= rampIntervalMs) {
    lastRampTime = now;

    // Check if direction reversal is requested while currently moving
    if (currentDir != targetDir && currentSpeed > 0.0f) {
      // Must decelerate to 0 before reversing to prevent back-EMF current spikes
      currentSpeed -= fastDecelRate;
      if (currentSpeed <= 0.0f) {
        currentSpeed = 0.0f;
        currentDir = targetDir;
      }
    } else {
      // Normal ramping towards targetSpeed
      float target = (state == MotorState::STOPPED || state == MotorState::BRAKING || targetSpeed == 0) 
                     ? 0.0f : (float)targetSpeed;

      if (currentSpeed < target) {
        currentSpeed += accelRate;
        if (currentSpeed > target) {
          currentSpeed = target;
        }
      } else if (currentSpeed > target) {
        currentSpeed -= activeDecelRate;
        if (currentSpeed < target) {
          currentSpeed = target;
        }
      }

      // Check for completion of stop/brake deceleration
      if (currentSpeed <= 0.0f) {
        currentSpeed = 0.0f;
        if (target == 0.0f) {
          if (isBraking) {
            state = MotorState::BRAKING;
          } else {
            state = MotorState::STOPPED;
          }
        }
      }
    }
  }

  // 2. Continuous output update (maintains software PWM when active)
  applyOutputs();
}
