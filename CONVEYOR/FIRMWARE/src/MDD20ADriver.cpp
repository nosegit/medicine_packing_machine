#include "MDD20ADriver.h"

MDD20ADriver::MDD20ADriver(uint8_t pwm_pin, uint8_t dir_pin) {
  pwmPin = pwm_pin;
  dirPin = dir_pin;

  targetSpeed = 255;
  currentSpeed = 0.0f;
  currentDir = DIR_FORWARD;
  targetDir = DIR_FORWARD;
  invertDir = false;

  state = MotorState::STOPPED;
  isBraking = false;

  // Defaults: 10ms ramp interval
  // accelRate = 10.0f (~250ms ramp up 0->255 to reduce inrush current)
  // decelRate = 15.0f (~170ms normal stop ramp-down)
  // fastDecelRate = 35.0f (~70ms fast ramp-down on sensor stop)
  rampIntervalMs = 10;
  accelRate = 10.0f;
  decelRate = 15.0f;
  fastDecelRate = 35.0f;
  activeDecelRate = decelRate;
  lastRampTime = 0;

  useSoftPwm = false;
  softPwmPeriodUs = 4000; // 250 Hz software PWM fallback
  softPwmCycleStartUs = 0;
}

void MDD20ADriver::begin() {
  pinMode(pwmPin, OUTPUT);
  pinMode(dirPin, OUTPUT);

  useSoftPwm = (digitalPinToTimer(pwmPin) == NOT_ON_TIMER);

  stopImmediate();
}

void MDD20ADriver::setRampInterval(unsigned long intervalMs) {
  rampIntervalMs = (intervalMs > 0) ? intervalMs : 1;
}

void MDD20ADriver::setRampRates(float accel, float decel, float fastDecel) {
  if (accel > 0.0f) accelRate = accel;
  if (decel > 0.0f) decelRate = decel;
  if (fastDecel > 0.0f) fastDecelRate = fastDecel;
}

void MDD20ADriver::setAccelRate(float accel) {
  if (accel > 0.0f) accelRate = accel;
}

void MDD20ADriver::setDecelRate(float decel) {
  if (decel > 0.0f) decelRate = decel;
}

void MDD20ADriver::setFastDecelRate(float fastDecel) {
  if (fastDecel > 0.0f) fastDecelRate = fastDecel;
}

void MDD20ADriver::setSoftPwmPeriodUs(unsigned long periodUs) {
  if (periodUs >= 500) softPwmPeriodUs = periodUs;
}

void MDD20ADriver::setInvertDir(bool invert) {
  invertDir = invert;
}

void MDD20ADriver::setSpeed(uint8_t speed) {
  targetSpeed = speed;
  if (state == MotorState::FORWARD || state == MotorState::REVERSE) {
    if (currentSpeed > targetSpeed) {
      activeDecelRate = decelRate;
    }
  }
}

void MDD20ADriver::setDir(uint8_t dir) {
  targetDir = (dir == 0) ? DIR_FORWARD : DIR_REVERSE;
  if (state == MotorState::STOPPED || state == MotorState::BRAKING || currentSpeed <= 0.01f) {
    currentDir = targetDir;
  }
}

void MDD20ADriver::move() {
  isBraking = false;
  state = (targetDir == DIR_FORWARD) ? MotorState::FORWARD : MotorState::REVERSE;
}

void MDD20ADriver::move(uint8_t dir, uint8_t speed) {
  setDir(dir);
  setSpeed(speed);
  move();
}

void MDD20ADriver::forward(uint8_t speed) {
  move(DIR_FORWARD, speed);
}

void MDD20ADriver::reverse(uint8_t speed) {
  move(DIR_REVERSE, speed);
}

void MDD20ADriver::stop(bool fast) {
  targetSpeed = 0;
  isBraking = false;
  activeDecelRate = fast ? fastDecelRate : decelRate;
}

void MDD20ADriver::brake(bool fast) {
  targetSpeed = 0;
  isBraking = true;
  activeDecelRate = fast ? fastDecelRate : decelRate;
}

void MDD20ADriver::stopImmediate() {
  state = MotorState::STOPPED;
  targetSpeed = 0;
  currentSpeed = 0.0f;
  isBraking = false;
  writePwm(0);
  digitalWrite(dirPin, invertDir ? HIGH : LOW);
}

void MDD20ADriver::brakeImmediate() {
  state = MotorState::BRAKING;
  targetSpeed = 0;
  currentSpeed = 0.0f;
  isBraking = true;
  writePwm(0);
}

void MDD20ADriver::writePwm(uint8_t val) {
  if (!useSoftPwm) {
    analogWrite(pwmPin, val);
    return;
  }

  if (val == 0) {
    digitalWrite(pwmPin, LOW);
  } else if (val == 255) {
    digitalWrite(pwmPin, HIGH);
  } else {
    unsigned long nowUs = micros();
    unsigned long elapsedUs = nowUs - softPwmCycleStartUs;
    if (elapsedUs >= softPwmPeriodUs) {
      softPwmCycleStartUs = nowUs;
      elapsedUs = 0;
    }
    unsigned long onTimeUs = ((unsigned long)val * softPwmPeriodUs) / 255UL;
    digitalWrite(pwmPin, (elapsedUs < onTimeUs) ? HIGH : LOW);
  }
}

void MDD20ADriver::applyOutputs() {
  uint8_t effectiveDir = invertDir ? (1 - currentDir) : currentDir;
  digitalWrite(dirPin, (effectiveDir == DIR_FORWARD) ? LOW : HIGH);

  if (state == MotorState::STOPPED || state == MotorState::BRAKING) {
    writePwm(0);
  } else {
    writePwm((uint8_t)(currentSpeed + 0.5f));
  }
}

void MDD20ADriver::update() {
  unsigned long now = millis();

  if (now - lastRampTime >= rampIntervalMs) {
    lastRampTime = now;

    // Decelerate to 0 before changing direction to avoid back-EMF spikes
    if (currentDir != targetDir && currentSpeed > 0.0f) {
      currentSpeed -= fastDecelRate;
      if (currentSpeed <= 0.0f) {
        currentSpeed = 0.0f;
        currentDir = targetDir;
      }
    } else {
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

      if (currentSpeed <= 0.0f) {
        currentSpeed = 0.0f;
        if (target == 0.0f) {
          state = isBraking ? MotorState::BRAKING : MotorState::STOPPED;
        }
      }
    }
  }

  applyOutputs();
}
