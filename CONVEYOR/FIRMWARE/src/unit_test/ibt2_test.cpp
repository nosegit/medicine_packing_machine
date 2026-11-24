#include <Arduino.h>
#include "Blinker.h"
#include "IBT2Driver.h"

/*
 * IBT-2 Motor Driver Test - Forward Motion & Ramp Validation
 * 
 * Hardware Pin Mapping:
 *   Pin 21: r_pwm (Right PWM / Forward PWM)
 *   Pin 20: l_pwm (Left PWM / Reverse PWM)
 *   Pin 19: r_en  (Right Enable)
 *   Pin 18: l_en  (Left Enable)
 * 
 * Features:
 *   - Automatic forward run on startup with smooth ramp-up (~250ms) to eliminate stall inrush current.
 *   - Fast ramp-down (~70ms) + dynamic brake to eliminate back-EMF inductive spikes.
 *   - Non-blocking cooperative multi-tasking (no delay in loop).
 *   - Real-time Serial telemetry reporting current speed, target speed, and driver state.
 *   - Interactive Serial commands to change speed or test stop/brake profiles.
 */

#define IBT2_R_PWM 21
#define IBT2_L_PWM 20
#define IBT2_R_EN  19
#define IBT2_L_EN  18

Blinker blink;
IBT2Driver motor(IBT2_R_PWM, IBT2_L_PWM, IBT2_R_EN, IBT2_L_EN);

// Available speed levels: 25%, 50%, 75%, 100%
const uint8_t SPEED_LEVELS[4]  = {64, 128, 191, 255};
const uint8_t SPEED_PERCENT[4] = {25,  50,  75, 100};
uint8_t speedIndex = 3; // Starts at 100% (PWM 255) for clear validation of full voltage

// Telemetry timer
unsigned long lastTelemetryTime = 0;
const unsigned long TELEMETRY_INTERVAL_MS = 500; // Report every 500ms

void print_help();
void serial_update();
void telemetry_update();

void setup() {
  blink.begin();
  Serial.begin(115200);

  // Initialize IBT-2 driver
  motor.begin();
  // Configure ramp: accel = 10.0f (~250ms), normal decel = 15.0f (~170ms), fast decel = 35.0f (~70ms)
  motor.setRampRates(10.0f, 15.0f, 35.0f);

  Serial.println("==================================================================");
  Serial.println("===       IBT-2 MOTOR DRIVER TEST (FORWARD RUN & RAMP)         ===");
  Serial.println("==================================================================");
  Serial.println("Pins: 21(RPWM)  20(LPWM)  19(R_EN)  18(L_EN)");
  Serial.println("Profile: Smooth Ramp-Up (~250ms) + Fast Ramp-Down (~70ms) Brake");
  Serial.print("Initial Forward Target Speed: PWM ");
  Serial.print(SPEED_LEVELS[speedIndex]);
  Serial.print(" (");
  Serial.print(SPEED_PERCENT[speedIndex]);
  Serial.println("%)");
  Serial.println("==================================================================");
  print_help();

  // Launch motor forward immediately
  Serial.println(">>> [AUTO-START] Launching motor FORWARD with smooth ramp-up...");
  motor.forward(SPEED_LEVELS[speedIndex]);
}

void loop() {
  blink.update();
  motor.update(); // Must be called continuously for ramp & soft PWM generator
  serial_update();
  telemetry_update();
}

// Telemetry output every TELEMETRY_INTERVAL_MS
void telemetry_update() {
  unsigned long now = millis();
  if (now - lastTelemetryTime >= TELEMETRY_INTERVAL_MS) {
    lastTelemetryTime = now;

    Serial.print("[IBT-2] State: ");
    switch (motor.getState()) {
      case IBT2Driver::MotorState::STOPPED:  Serial.print("STOPPED "); break;
      case IBT2Driver::MotorState::FORWARD:  Serial.print("FORWARD "); break;
      case IBT2Driver::MotorState::REVERSE:  Serial.print("REVERSE "); break;
      case IBT2Driver::MotorState::BRAKING:  Serial.print("BRAKING "); break;
    }

    Serial.print(" | PWM: ");
    Serial.print(motor.getCurrentSpeed());
    Serial.print(" / ");
    Serial.print(motor.getTargetSpeed());

    if (motor.isRamping()) {
      Serial.print(" (RAMPING)");
    } else if (motor.isBraked()) {
      Serial.print(" (BRAKED)");
    } else if (motor.isRunning()) {
      Serial.print(" (STEADY)");
    } else {
      Serial.print(" (IDLE)");
    }
    Serial.println();
  }
}

// Interactive Serial Monitor controls
void serial_update() {
  if (Serial.available() > 0) {
    char c = Serial.read();

    if (c == 'F' || c == 'f') {
      Serial.print("Serial: Move FORWARD -> Speed PWM ");
      Serial.print(SPEED_LEVELS[speedIndex]);
      Serial.print(" (");
      Serial.print(SPEED_PERCENT[speedIndex]);
      Serial.println("%) with smooth ramp-up");
      motor.forward(SPEED_LEVELS[speedIndex]);
    } else if (c == 'S' || c == 's') {
      Serial.println("Serial: STOP motor (Normal Ramp-Down to coast)");
      motor.stop(false);
    } else if (c == 'B' || c == 'b' || c == 'K' || c == 'k') {
      Serial.println("Serial: BRAKE motor (Fast Ramp-Down + Low-Side Dynamic Brake)");
      motor.brake(true);
    } else if (c == '!') {
      Serial.println("Serial: EMERGENCY IMMEDIATE STOP (No Ramp)");
      motor.brakeImmediate();
    } else if (c == '+' || c == '=') {
      speedIndex = (speedIndex + 1) % 4;
      Serial.print("Speed increased to: ");
      Serial.print(SPEED_PERCENT[speedIndex]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[speedIndex]);
      Serial.println(")");
      if (motor.isRunning()) {
        motor.setSpeed(SPEED_LEVELS[speedIndex]);
      }
    } else if (c == '-' || c == '_') {
      speedIndex = (speedIndex + 3) % 4;
      Serial.print("Speed decreased to: ");
      Serial.print(SPEED_PERCENT[speedIndex]);
      Serial.print("% (PWM: ");
      Serial.print(SPEED_LEVELS[speedIndex]);
      Serial.println(")");
      if (motor.isRunning()) {
        motor.setSpeed(SPEED_LEVELS[speedIndex]);
      }
    } else if (c == '1') {
      speedIndex = 0;
      Serial.println("Speed set to 25% (PWM 64)");
      motor.forward(SPEED_LEVELS[speedIndex]);
    } else if (c == '2') {
      speedIndex = 1;
      Serial.println("Speed set to 50% (PWM 128)");
      motor.forward(SPEED_LEVELS[speedIndex]);
    } else if (c == '3') {
      speedIndex = 2;
      Serial.println("Speed set to 75% (PWM 191)");
      motor.forward(SPEED_LEVELS[speedIndex]);
    } else if (c == '4') {
      speedIndex = 3;
      Serial.println("Speed set to 100% MAX SPEED (PWM 255)");
      motor.forward(SPEED_LEVELS[speedIndex]);
    } else if (c == '?' || c == 'h') {
      print_help();
    }
  }
}

void print_help() {
  Serial.println("--- Serial Commands Menu ---");
  Serial.println(" 'F'       : Run Motor FORWARD (Smooth Ramp-Up)");
  Serial.println(" 'S'       : STOP Motor (Normal Ramp-Down)");
  Serial.println(" 'B' / 'K' : BRAKE Motor (Fast Ramp-Down + Dynamic Brake)");
  Serial.println(" '!'       : EMERGENCY IMMEDIATE BRAKE (No Ramp)");
  Serial.println(" '1'..'4'  : Set Speed (1=25%, 2=50%, 3=75%, 4=100%)");
  Serial.println(" '+' / '-' : Cycle Speed Up / Down");
  Serial.println(" '?'       : Print this Help Menu");
  Serial.println("----------------------------");
}
