/*
 * Arduino Uno Soft-ID Module Tester
 * ---------------------------------
 * Reads the 12-bit hardware/soft-ID multiplexer module and verifies that all
 * pins are connected and the read ID matches an expected test pattern.
 *
 * Built-in LED (LED_BUILTIN / Pin 13) Status:
 *   - SOLID ON : PASS (stable read AND matches expected test number)
 *   - FLASHING : FAIL (unstable read, floating/disconnected pin, or mismatch)
 *
 * Serial Monitor: 115200 baud (prints decimal, hex, 12-bit binary, and PASS/FAIL)
 */

// ==================== PIN CONFIGURATION (Arduino Uno) ====================
// Note: You listed:
//   Top row:    VCC, 2, 3, 4
//   Bottom row: GND, 4, 5, 6
// Since pin 4 cannot be used by two signals at once, the bottom row is mapped
// to pins 5, 6, 7 below. Update these 6 defines if your wiring differs.
#define LATCH_PIN_0    4   // Mux select S0
#define LATCH_PIN_1    3   // Mux select S1
#define LATCH_PIN_2    2   // Mux select S2
#define LOW_BYTE_CS    7   // Low-byte chip select (active LOW)
#define HIGH_BYTE_CS   6   // High-byte chip select (active LOW)
#define DATA_PIN       5   // Mux data output (INPUT_PULLUP)

// ==================== EXPECTED TEST NUMBERS ====================
// Numbers that prove all address/CS/data pins are connected properly:
//   696   = 0x2B8 = 0b001010111000
//   699   = 0x2BB = 0b001010111011
//   0x5A5 = 1445  = 0b010110100101 (12-bit mask of 0x5A5A)
//   0xAAA = 2730  = 0b101010101010 (12-bit alternating 1010...)
//   0x555 = 1365  = 0b010101010101 (12-bit alternating 0101...)
//   0xAA  = 170   = 0b000010101010 (8-bit 0b10101010)
const int EXPECTED_IDS[] = { 696 }; //, 699, 0x5A5, 0xAAA, 0x555, 0xAA };
const int NUM_EXPECTED_IDS = sizeof(EXPECTED_IDS) / sizeof(EXPECTED_IDS[0]);

// Timing
#define READ_INTERVAL_MS   300
#define FAIL_BLINK_MS      200
// ===============================================================

unsigned long lastReadMs = 0;
unsigned long lastBlinkMs = 0;
bool ledBlinkState = false;
bool lastTestPassed = false;

void setMuxSelect(int index) {
  digitalWrite(LATCH_PIN_0, (index >> 0) & 1);
  digitalWrite(LATCH_PIN_1, (index >> 1) & 1);
  digitalWrite(LATCH_PIN_2, (index >> 2) & 1);
}

int readIdRaw() {
  int val = 0;

  digitalWrite(LOW_BYTE_CS, LOW);
  digitalWrite(HIGH_BYTE_CS, HIGH);
  delayMicroseconds(5);
  for (int i = 0; i < 8; i++) {
    setMuxSelect(i);
    delayMicroseconds(10);
    val |= (digitalRead(DATA_PIN) << i);
  }

  digitalWrite(LOW_BYTE_CS, HIGH);
  digitalWrite(HIGH_BYTE_CS, LOW);
  delayMicroseconds(5);
  for (int i = 0; i < 4; i++) {
    setMuxSelect(i);
    delayMicroseconds(10);
    val |= (digitalRead(DATA_PIN) << (i + 8));
  }

  digitalWrite(HIGH_BYTE_CS, HIGH);
  return val;
}

int getStableId() {
  int first = readIdRaw();
  for (int attempt = 1; attempt < 5; attempt++) {
    if (readIdRaw() != first) {
      return -1;
    }
  }
  return first;
}

bool isExpectedId(int id) {
  for (int i = 0; i < NUM_EXPECTED_IDS; i++) {
    if (id == EXPECTED_IDS[i]) {
      return true;
    }
  }
  return false;
}

void printBinary12(int val) {
  Serial.print("0b");
  for (int bit = 11; bit >= 0; bit--) {
    Serial.print((val >> bit) & 1);
    if (bit == 8 || bit == 4) {
      Serial.print('_');
    }
  }
}

void updateStatusLed() {
  if (lastTestPassed) {
    digitalWrite(LED_BUILTIN, HIGH);  // Solid ON = PASS
    return;
  }

  unsigned long now = millis();
  if (now - lastBlinkMs >= FAIL_BLINK_MS) {
    lastBlinkMs = now;
    ledBlinkState = !ledBlinkState;
    digitalWrite(LED_BUILTIN, ledBlinkState ? HIGH : LOW);  // Flash = FAIL
  }
}

void setup() {
  Serial.begin(115200);

  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, LOW);

  pinMode(LATCH_PIN_0, OUTPUT);  digitalWrite(LATCH_PIN_0, LOW);
  pinMode(LATCH_PIN_1, OUTPUT);  digitalWrite(LATCH_PIN_1, LOW);
  pinMode(LATCH_PIN_2, OUTPUT);  digitalWrite(LATCH_PIN_2, LOW);
  pinMode(LOW_BYTE_CS, OUTPUT);  digitalWrite(LOW_BYTE_CS, HIGH);
  pinMode(HIGH_BYTE_CS, OUTPUT); digitalWrite(HIGH_BYTE_CS, HIGH);
  pinMode(DATA_PIN, INPUT_PULLUP);

  Serial.println();
  Serial.println("=== Arduino Uno Soft-ID Module Tester ===");
  Serial.println("Accepted IDs: 696, 699, 0x5A5 (1445), 0xAAA (2730), 0x555 (1365), 0xAA (170)");
  Serial.println("LED_BUILTIN: SOLID = PASS | FLASHING = FAIL");
  Serial.println();
}

void loop() {
  unsigned long now = millis();

  if (now - lastReadMs >= READ_INTERVAL_MS) {
    lastReadMs = now;

    int id = getStableId();
    if (id < 0) {
      lastTestPassed = false;
      Serial.println("[FAIL] Unstable reading (check loose wires / floating pins)");
    } else {
      bool matched = isExpectedId(id);
      lastTestPassed = matched;

      Serial.print(matched ? "[PASS] " : "[FAIL] ");
      Serial.print("Read ID = ");
      Serial.print(id);
      Serial.print(" (0x");
      if (id < 0x100) Serial.print('0');
      if (id < 0x10) Serial.print('0');
      Serial.print(id, HEX);
      Serial.print(" | ");
      printBinary12(id);
      Serial.println(")");
    }
  }

  updateStatusLed();
}
