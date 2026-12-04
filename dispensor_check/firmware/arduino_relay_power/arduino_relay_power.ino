/*
 * Arduino Uno / Nano USB-Serial Relay Power Controller
 * ----------------------------------------------------
 * Controls an Active-LOW power relay module wired to pin A5 from a PC over USB Serial.
 *
 * Wiring:
 *   - Relay IN   -> Pin A5
 *   - Relay VCC  -> 5V
 *   - Relay GND  -> GND
 *
 * Relay Logic (Active-LOW):
 *   - Power ON   -> A5 = LOW   (LED_BUILTIN ON)
 *   - Power OFF  -> A5 = HIGH  (LED_BUILTIN OFF)
 *
 * Serial Protocol (115200 baud, newline '\n' terminated):
 *   - PING          -> PONG_RELAY
 *   - POWER_ON      -> POWER_STATE_ON
 *   - POWER_OFF     -> POWER_STATE_OFF
 *   - POWER_TOGGLE  -> POWER_STATE_ON / POWER_STATE_OFF
 *   - STATUS        -> POWER_STATE_ON / POWER_STATE_OFF
 */

#define RELAY_PIN         A5
#define RELAY_ACTIVE_LOW  true
#define SERIAL_BAUD       115200

bool relayPowerOn = false;
char cmdBuf[48];
uint8_t cmdLen = 0;

void applyRelayState(bool on) {
  relayPowerOn = on;
  uint8_t level;
  if (RELAY_ACTIVE_LOW) {
    level = on ? LOW : HIGH;
  } else {
    level = on ? HIGH : LOW;
  }
  digitalWrite(RELAY_PIN, level);
  digitalWrite(LED_BUILTIN, on ? HIGH : LOW);
}

void printPowerState() {
  Serial.println(relayPowerOn ? "POWER_STATE_ON" : "POWER_STATE_OFF");
}

void handleCommand(const char* rawCmd) {
  // Trim leading/trailing whitespace and convert to uppercase in place
  char cmd[48];
  uint8_t outLen = 0;
  for (uint8_t i = 0; rawCmd[i] != '\0' && outLen < sizeof(cmd) - 1; i++) {
    char c = rawCmd[i];
    if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
      continue;
    }
    if (c >= 'a' && c <= 'z') {
      c = (char)(c - 'a' + 'A');
    }
    cmd[outLen++] = c;
  }
  cmd[outLen] = '\0';

  if (outLen == 0) {
    return;
  }

  if (strcmp(cmd, "PING") == 0) {
    Serial.println("PONG_RELAY");
  } else if (strcmp(cmd, "POWER_ON") == 0 || strcmp(cmd, "ON") == 0 || strcmp(cmd, "1") == 0) {
    applyRelayState(true);
    printPowerState();
  } else if (strcmp(cmd, "POWER_OFF") == 0 || strcmp(cmd, "OFF") == 0 || strcmp(cmd, "0") == 0) {
    applyRelayState(false);
    printPowerState();
  } else if (strcmp(cmd, "POWER_TOGGLE") == 0 || strcmp(cmd, "TOGGLE") == 0) {
    applyRelayState(!relayPowerOn);
    printPowerState();
  } else if (strcmp(cmd, "STATUS") == 0 || strcmp(cmd, "POWER_STATUS") == 0) {
    printPowerState();
  } else {
    Serial.print("ERR_UNKNOWN_CMD:");
    Serial.println(cmd);
  }
}

void setup() {
  // Preload OFF level before setting OUTPUT to avoid active-LOW power glitch at boot
  digitalWrite(RELAY_PIN, RELAY_ACTIVE_LOW ? HIGH : LOW);
  pinMode(RELAY_PIN, OUTPUT);

  pinMode(LED_BUILTIN, OUTPUT);
  applyRelayState(false);

  Serial.begin(SERIAL_BAUD);
  Serial.println("READY_RELAY_A5");
}

void loop() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\r') {
      continue;
    }
    if (c == '\n') {
      cmdBuf[cmdLen] = '\0';
      handleCommand(cmdBuf);
      cmdLen = 0;
    } else if (cmdLen < sizeof(cmdBuf) - 1) {
      cmdBuf[cmdLen++] = c;
    }
  }
}
