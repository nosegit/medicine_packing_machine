#include <Arduino.h>

/*
 * Direct Hardware Pin Test for IBT-2 Driver:
 *   Pin 21 (R_PWM): HIGH (+5V)
 *   Pin 20 (L_PWM): LOW  (0V)
 *   Pin 19 (R_EN) : HIGH (+5V)
 *   Pin 18 (L_EN) : HIGH (+5V)
 */

#define PIN_R_PWM 21
#define PIN_L_PWM 20
#define PIN_R_EN  19
#define PIN_L_EN  18

void setup() {
  Serial.begin(115200);

  // Set pin modes
  pinMode(PIN_R_PWM, OUTPUT);
  pinMode(PIN_L_PWM, OUTPUT);
  pinMode(PIN_R_EN, OUTPUT);
  pinMode(PIN_L_EN, OUTPUT);

  // Set exact requested pin states in setup
  digitalWrite(PIN_R_PWM, HIGH); // 21 HIGH
  digitalWrite(PIN_L_PWM, LOW);  // 20 LOW
  digitalWrite(PIN_R_EN, HIGH);  // 19 HIGH
  digitalWrite(PIN_L_EN, HIGH);  // 18 HIGH

  Serial.println("==========================================");
  Serial.println("===     IBT-2 DIRECT RAW PIN TEST      ===");
  Serial.println("==========================================");
  Serial.println("Pin 21 (R_PWM) -> HIGH (5V)");
  Serial.println("Pin 20 (L_PWM) -> LOW  (0V)");
  Serial.println("Pin 19 (R_EN)  -> HIGH (5V)");
  Serial.println("Pin 18 (L_EN)  -> HIGH (5V)");
  Serial.println("Outputs locked. Motor should spin forward at full speed.");
  Serial.println("==========================================");
}

void loop() {
  // Re-affirm pin states every second
  digitalWrite(PIN_R_PWM, HIGH);
  digitalWrite(PIN_L_PWM, LOW);
  digitalWrite(PIN_R_EN, HIGH);
  digitalWrite(PIN_L_EN, HIGH);

  delay(1000);
  Serial.println("[IBT-2 RAW] Active: 21=HIGH, 20=LOW, 19=HIGH, 18=HIGH");
}
