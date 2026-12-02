// ==========================================
//        SMART PILL DISPENSER V7.5
//   Non-blocking | Serial | Status-Query
//   Hard-coded ID + ID-board verification
//   Selectable ID source
//   RGB status LED + background ID retry
//   Proactive mismatch notification (3 methods)
//   WiFi OTA firmware update
//   Platform: ESP32-C3
// ==========================================
//
// What's new in V7.5 (vs V7.4):
//
//   [A] Patchable HARD_ID — one .bin for every board
//     HARD_ID is no longer baked into the code as a compile-time constant.
//     Its value is stored ONCE in a tagged flash constant (ID_SLOT):
//
//         "@@HARD_ID@@\0" (12 bytes) + uint16 id (little-endian)
//
//     and every place that used HARD_ID now reads MY_ID (= ID_SLOT.id) at
//     run time.  `volatile` stops the compiler from folding the value into the
//     code, so changing those 2 bytes in the .bin changes the unit's ID
//     everywhere (static IP, OTA hostname, replies, mismatch check, stagger).
//
//     - Arduino IDE (USB or network port): set #define HARD_ID as before —
//       that value becomes the default stored in ID_SLOT.
//     - OTA Uploader program: compile ONCE, the uploader finds the tag,
//       writes each board's ID, recomputes the image checksum + SHA-256 and
//       sends it.  The source .bin on disk is never modified.
//
//     Wire protocol is unchanged (replies still say HARD_<id> etc.).
//
// What's new in V7 (vs V6):
//
//   [0] V7.3 manual LED override API
//     SET_LED_<id>_<color>  overrides the automatic LED status routine and
//     holds the LED at the requested colour until further notice.
//     SET_LED_<id>_NORMAL   releases the override and hands control back to
//     the status routine (ID-match colour / blue during dispense / etc.).
//     Valid colours: RED GREEN BLUE YELLOW ORANGE PURPLE WHITE OFF
//     Available on both RS-485 and WiFi.
//     OTA (white) and JOB_BUSY (blue) still take priority — they set the LED
//     directly in their own code paths regardless of override state.
//
//   [0b] V7.2 boot-speed improvements (vs V7.1)
//     ledSelfTest step reduced 200 ms → 100 ms  (saves 700 ms)
//     readBoardIdFromHardware reads immediately on first attempt; delay(500)
//       only inserted between subsequent retries  (saves ≥500 ms in best case)
//     WiFi is now non-blocking: WiFi.begin() is called at the end of setup()
//       and the connection completes in loop() via pollWifiService().  The
//       status LED goes green/red as soon as the ID board is confirmed —
//       no longer blocked by the 10-second WiFi timeout.
//     Net result: green LED visible within ~800 ms of power-on (previously
//       could take up to ~12 seconds in worst case).
//
//   [1] WiFi OTA firmware update
//     Each unit connects to WiFi at boot (10 s timeout — unit keeps working
//     on RS-485 if WiFi is unavailable).  Once connected, ArduinoOTA
//     listens so new firmware can be pushed wirelessly from the Arduino IDE
//     or a script, with no USB cables.
//
//     OTA hostname: "dispenser-<HARD_ID>"  e.g. dispenser-86
//       → Lets you target one unit by name, or loop through all IDs in a script.
//     OTA password: set via OTA_PASSWORD define below.
//
//     LED colours during WiFi / OTA:
//       Yellow flashing  – connecting to WiFi at boot
//       White solid      – OTA transfer in progress
//       Green            – OTA complete (unit reboots immediately after)
//       Orange solid     – OTA error
//
//     New serial command:
//       GET_WIFI_STATUS_<id>  →  WIFI_CONNECTED_<id>_IP_<ip>
//                             or  WIFI_DISCONNECTED_<id>
//
//     Boot-time WiFi status (WIFI_CONNECTED_HARD_<id>_IP_<ip> / WIFI_TIMEOUT_HARD_<id>)
//     is DEBUG-only now (not sent over Serial in normal operation) — query
//     current status any time with GET_WIFI_STATUS_<id> instead.
//
//     During OTA, the motor is stopped immediately and the main loop is
//     suspended until the transfer completes (or fails), then normal
//     operation resumes (or the unit reboots on success).
//
//   [2] Proactive ID-mismatch notification (3 methods)
//
//     Method A – Boot-time staggered alert
//       After boot, if HARD_ID ≠ BOARD_ID, the unit waits
//       (HARD_ID % 100) * 20 ms then broadcasts an unsolicited
//       ALERT_MISMATCH line.  Same alert fires on any MATCH→MISMATCH
//       transition detected by the background ID poll.
//
//     Method B – Piggyback alert on every response
//       An extra ALERT_MISMATCH line is appended immediately after every
//       normal response while a mismatch persists.
//
//     Method C – SCAN_MISMATCH broadcast
//       Master sends "SCAN_MISMATCH" (no ID field).  Only mismatched units
//       reply (staggered), matching units stay silent.
//
//     Unsolicited format:   ALERT_MISMATCH_HARD_<h>_BOARD_<b>
//     SCAN_MISMATCH reply:  MISMATCH_REPORT_HARD_<h>_BOARD_<b>
//
//   [3] Static IP addressing
//     Each unit now requests a fixed IP of 192.168.32.<HARD_ID> instead of
//     DHCP, so its address is predictable from its HARD_ID (e.g. HARD_ID=32
//     -> 192.168.32.32).  Falls back to DHCP automatically if WiFi.config()
//     fails.  Adjust the gateway/subnet/DNS in the "Static IP configuration"
//     block if your network layout differs.
//
//   [4] Firmware version query
//     New FIRMWARE_VERSION define (bump it on every firmware change).
//     GET_VERSION_<id> returns it directly, and it's now piggybacked on every
//     PING_<id> reply (ONLINE_<id>_VER_<version>) so a simple ping also tells
//     you which firmware a unit is running — handy for spotting units that
//     still need an OTA update.
//
//   [5] Read-only command API over WiFi
//     Query commands (PING, GET_VERSION, STATUS_D, CHECK_ID, GET_BOARD_ID,
//     GET_ID_SOURCE, GET_WIFI_STATUS, SCAN_MISMATCH) now also work over a
//     plain TCP socket on port CMD_SERVER_PORT (4210), not just RS-485 —
//     connect, send "PING_32\n", read the reply.
//
//     State-changing commands (DISPENSE_, RESET_D, SET_ID_SOURCE_HARD_/
//     _BOARD_) are REJECTED over WiFi with ERROR_READONLY_WIFI — only the
//     physically-wired RS-485 bus can actuate a unit. This keeps WiFi
//     strictly a monitoring/diagnostic channel.
//
//     Only one WiFi command client at a time; a new connection replaces the
//     old one. RS-485 keeps working at the same time regardless.
//
// What's new in V6 (vs V5):
//   RGB status LED, background ID polling with confirmation count.
//
// What's new in V5 (vs V4):
//   DEBOUNCE_MS – 10 ms software debounce between sensor pulses.
//
// What's new in V4 (vs V3):
//   HARD_ID, IdSource.
//
// ── Full protocol ─────────────────────────────────────────────────────────────
//   PING_<id>                  -> ONLINE_<id>_VER_<version>
//   GET_VERSION_<id>           -> VERSION_<id>_<version>
//   DISPENSE_<id>_<qty>        -> ACK_DISPENSE_<id>_<qty>
//   STATUS_D<id>               -> STATUS_D<id>_IDLE / BUSY_<n>/<total> / DONE_<count> / ERROR
//   RESET_D<id>                -> RESET_DONE_<newActiveId>_BOARD_<boardId>_MATCH / _MISMATCH
//   CHECK_ID_<id>              -> ID_MATCH_<id>  or  ID_MISMATCH_HARD_<hard>_BOARD_<board>
//   GET_BOARD_ID_<id>          -> BOARD_ID_<id>_<boardID>
//   GET_ID_SOURCE_<id>         -> ID_SOURCE_HARD_<id>  or  ID_SOURCE_BOARD_<id>
//   SET_LED_<id>_<color>              -> ACK_LED_<id>_<color>            solid override
//   SET_LED_<id>_<color>_<ms>         -> ACK_LED_<id>_<color>_<ms>       blink equal on/off (ms each)
//   SET_LED_<id>_<color>_<on>_<off>   -> ACK_LED_<id>_<color>_<on>_<off> blink unequal on/off (ms)
//   SET_LED_<id>_NORMAL               -> ACK_LED_<id>_NORMAL             release override
//   SET_ID_SOURCE_HARD_<id>    -> ID_SOURCE_SET_HARD_<newActiveId>
//   SET_ID_SOURCE_BOARD_<id>   -> ID_SOURCE_SET_BOARD_<newActiveId>
//   SCAN_MISMATCH              -> MISMATCH_REPORT_HARD_<hard>_BOARD_<board>  (mismatch units only)
//   GET_WIFI_STATUS_<id>       -> WIFI_CONNECTED_<id>_IP_<ip>  or  WIFI_DISCONNECTED_<id>
//
// Unsolicited messages (unit → master):
//   OTA_START_HARD_<id>
//   OTA_DONE_HARD_<id>
//   OTA_ERROR_HARD_<id>_CODE_<code>
//   ALERT_MISMATCH_HARD_<hard>_BOARD_<board>

#include <Arduino.h>
#include <WiFi.h>
#include <ArduinoOTA.h>


// ── Board identity ───────────────────────────────────────────────────────────
// !! CHANGE THIS before uploading from the Arduino IDE !!
// (Ignored when uploading with the OTA Uploader program — it patches ID_SLOT
//  in the .bin for each board automatically.)
#define HARD_ID  9 

#define DEBUG false

#if DEBUG

  #define DPRINT(fmt, ...)  Serial.printf(fmt, ##__VA_ARGS__)
#else
  #define DPRINT(fmt, ...)
#endif

// ── Pins ─────────────────────────────────────────────────────────────────────
#define SENSOR_PIN        5
#define MOTOR_PIN        10
#define BAUD_RATE    9600

// Software debounce
#define DEBOUNCE_MS       100
#define DEBOUNCE_US       (DEBOUNCE_MS * 1000UL)

// Multiplexer / hardware-ID reader
#define LATCH_PIN_0       0
#define LATCH_PIN_1       1
#define LATCH_PIN_2       2
#define LOW_BYTE_CS       4
#define HIGH_BYTE_CS      7
#define DATA_PIN          3

// RGB status LED (common cathode: PWM duty 255 = full on)
#define RGB_RED_PIN        6
#define RGB_GREEN_PIN      8
#define RGB_BLUE_PIN       9

// Tagged, patchable copy of HARD_ID that ends up in flash (.rodata) and in
// the .bin.  Layout (14 bytes):  "@@HARD_ID@@\0" + uint16 id (little-endian).
//   const     → stored in flash, part of the firmware image
//   volatile  → compiler must read it at run time (never folds it to 16)
//   used      → linker must keep it even if it looks unused
// DO NOT rename the tag or change the layout — the OTA Uploader searches for it.
volatile const struct {
  char     tag[12];
  uint16_t id;
} ID_SLOT __attribute__((used)) = { "@@HARD_ID@@", HARD_ID };

// Use MY_ID everywhere in code instead of HARD_ID.
#define MY_ID  ((int)ID_SLOT.id)

// ── Firmware version ──────────────────────────────────────────────────────────
// Bump this whenever firmware is changed/re-uploaded. Queryable via GET_VERSION_
// and piggybacked on every PING_ reply so the master can spot stale units.
#define FIRMWARE_VERSION  "V7.5"

// ── WiFi / OTA credentials ───────────────────────────────────────────────────
// !! CHANGE these to match your network before uploading !!
#define WIFI_SSID          "ESP32_UPLOAD"
#define WIFI_PASS          "LBS_ESP32_UPLOAD"
// OTA upload password — must match what you enter in Arduino IDE / espota.py
// Set to "" to disable password (not recommended on a shared network).
#define OTA_PASSWORD       "dispenser-ota"
// How long to wait for WiFi before giving up and running on RS-485 only.
#define WIFI_TIMEOUT_MS    10000

// ── Static IP configuration ──────────────────────────────────────────+────────
// Each unit gets a static IP of 192.168.32.<HARD_ID> so it's always reachable
// at the same address (matches the unit's HARD_ID, e.g. HARD_ID=32 -> .32).
IPAddress local_IP(192, 168, 32, MY_ID);
IPAddress gateway(192, 168, 1, 1);
IPAddress subnet(255, 255, 0, 0);
IPAddress primaryDNS(8, 8, 8, 8);
IPAddress secondaryDNS(8, 8, 4, 4);

// ── WiFi command channel ──────────────────────────────────────────────────────
// A plain TCP socket that accepts the exact same text commands as RS-485
// (one command per line, same replies) — lets the master control a unit over
// WiFi as well as, or instead of, the wired bus. Single client at a time.
#define CMD_SERVER_PORT   4210
WiFiServer cmdServer(CMD_SERVER_PORT);
WiFiClient wifiCmdClient;

// Where respond()/handleCommand() send their reply for the command currently
// being processed — set to &Serial or &wifiCmdClient right before each call.
Print* activeOutput = &Serial;

// ── Mismatch alert stagger ────────────────────────────────────────────────────
#define ALERT_STAGGER_MS  20

// ── Interrupt-driven pill counter ─────────────────────────────────────────────
volatile int           pillCount   = 0;
volatile unsigned long lastTrigUs  = 0;

void IRAM_ATTR sensorISR() {
  unsigned long now = micros();
  if ((now - lastTrigUs) >= DEBOUNCE_US) {
    pillCount++;
    lastTrigUs = now;
  }
}

// ── Job state machine ─────────────────────────────────────────────────────────
enum JobState { JOB_IDLE, JOB_BUSY, JOB_DONE, JOB_ERROR };
JobState jobState  = JOB_IDLE;
int      targetQty = 0;
int      resultQty = 0;

// ── OTA state flag ────────────────────────────────────────────────────────────
// Set true inside OTA onStart callback; main loop suspends until OTA ends.
bool otaInProgress = false;

// ── WiFi/OTA initialisation state (V7.2 non-blocking WiFi) ───────────────────
// WiFi.begin() is called during setup() and the connection completes in the
// background.  Once WL_CONNECTED is seen in loop(), OTA + cmdServer are
// started exactly once.  This decouples the green-LED moment (ID confirmed)
// from WiFi latency — the status LED goes green as soon as the ID board is
// verified, regardless of how long WiFi takes to associate.
bool wifiServiceStarted = false;

// ── Manual LED override (V7.3) + blink (V7.4) ───────────────────────────────
// ledManualOverride: when true, updateStatusLed() hands control to the blink
//   engine below instead of showing the automatic ID/job status colour.
// ledBlinkActive:    when true the LED toggles between the chosen colour and
//   OFF on a non-blocking timer; when false the colour is solid.
// ledBlinkOnMs / ledBlinkOffMs: on and off durations in milliseconds.
// ledOverrideColor:  colour name used by the blink engine to restore the ON
//   phase (it calls applyLedColor() which is defined just below setColor()).
bool          ledManualOverride = false;
bool          ledBlinkActive    = false;
bool          ledBlinkIsOn      = true;
unsigned long ledBlinkOnMs      = 0;
unsigned long ledBlinkOffMs     = 0;
unsigned long lastLedBlinkMs    = 0;
String        ledOverrideColor  = "";

// ── Hardware-ID reader ────────────────────────────────────────────────────────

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
    val |= digitalRead(DATA_PIN) << i;
  }
  digitalWrite(LOW_BYTE_CS, HIGH);
  digitalWrite(HIGH_BYTE_CS, LOW);
  delayMicroseconds(5);
  for (int i = 0; i < 4; i++) {
    setMuxSelect(i);
    delayMicroseconds(10);
    val |= digitalRead(DATA_PIN) << (i + 8);
  }
  return val;
}

int getStableId() {
  // Blank LED briefly to avoid PWM noise during ID read (< 1 ms)
  setColor(0, 0, 0);
  int first = readIdRaw();
  for (int attempt = 1; attempt < 5; attempt++) {
    if (readIdRaw() != first) return -1;
  }
  return first;
}

// ── ID source selection ───────────────────────────────────────────────────────
enum IdSource { USE_HARD_ID, USE_BOARD_ID };
IdSource idSource    = USE_HARD_ID;
int      boardID     = -1;
int      prevIdStatus = -1;

int activeId() {
  return (idSource == USE_HARD_ID) ? MY_ID : boardID;
}

bool checkIdMatch() {
  return (boardID == MY_ID);
}

// ── Board ID reader (blocking — boot and RESET_D only) ────────────────────────
// V7.2: reads immediately on the first attempt; delay(retryMs) only inserted
// between subsequent retries.  Previously a mandatory 500 ms delay happened
// even when the ID board was already ready, adding needless latency to boot.
void readBoardIdFromHardware(int maxAttempts = 3, int retryMs = 500) {
  boardID = -1;
  for (int attempt = 0; attempt < maxAttempts; attempt++) {
    if (attempt > 0) delay(retryMs);   // wait between retries, NOT before the first try
    boardID = getStableId();
    DPRINT("ID attempt %d: got %d\n", attempt, boardID);
    if (boardID >= 1 && boardID <= 1024) break;
  }
}

// ── ID status + RGB LED ───────────────────────────────────────────────────────
#define ID_NOT_FOUND  0
#define ID_MISMATCH   1
#define ID_MATCH      2

int getIdStatus() {
  if (boardID < 1 || boardID > 1024) return ID_NOT_FOUND;
  return checkIdMatch() ? ID_MATCH : ID_MISMATCH;
}

uint8_t lastColorR = 0xFF, lastColorG = 0xFF, lastColorB = 0xFF;

void setColor(uint8_t r, uint8_t g, uint8_t b) {
  if (r == lastColorR && g == lastColorG && b == lastColorB) return;
  lastColorR = r; lastColorG = g; lastColorB = b;
  analogWrite(RGB_RED_PIN,   r);
  analogWrite(RGB_GREEN_PIN, g);
  analogWrite(RGB_BLUE_PIN,  b);
}

#define COLOR_OFF()     setColor(0,   0,   0)
#define COLOR_RED()     setColor(255, 0,   0)
#define COLOR_GREEN()   setColor(0,   255, 0)
#define COLOR_BLUE()    setColor(0,   0,   255)
#define COLOR_YELLOW()  setColor(255, 200, 0)
#define COLOR_ORANGE()  setColor(255, 60,  0)
#define COLOR_PURPLE()  setColor(160, 0,   255)
#define COLOR_WHITE()   setColor(255, 255, 255)

// Apply a named colour — used by SET_LED handler and the blink engine.
void applyLedColor(const String& c) {
  if      (c == "RED")    { COLOR_RED(); }
  else if (c == "GREEN")  { COLOR_GREEN(); }
  else if (c == "BLUE")   { COLOR_BLUE(); }
  else if (c == "YELLOW") { COLOR_YELLOW(); }
  else if (c == "ORANGE") { COLOR_ORANGE(); }
  else if (c == "PURPLE") { COLOR_PURPLE(); }
  else if (c == "WHITE")  { COLOR_WHITE(); }
  else                    { COLOR_OFF(); }   // "OFF" and fallback
}

bool isValidLedColor(const String& c) {
  return c == "RED" || c == "GREEN" || c == "BLUE" || c == "YELLOW" ||
         c == "ORANGE" || c == "PURPLE" || c == "WHITE" || c == "OFF";
}

void ledSelfTest() {
  const int stepMs = 100;   // V7.2: reduced from 200 ms to cut boot time by 700 ms
  COLOR_RED();    delay(stepMs);
  COLOR_GREEN();  delay(stepMs);
  COLOR_BLUE();   delay(stepMs);
  COLOR_YELLOW(); delay(stepMs);
  COLOR_ORANGE(); delay(stepMs);
  COLOR_PURPLE(); delay(stepMs);
  COLOR_WHITE();  delay(stepMs);
  COLOR_OFF();
}

const unsigned long LED_BLINK_INTERVAL_MS = 300;
unsigned long        lastBlinkToggleMs    = 0;
bool                 blinkOn              = false;

void updateStatusLed() {
  // OTA in progress: solid White (set directly in OTA callbacks — nothing to do here)
  if (otaInProgress) return;

  // Dispensing: solid Blue — higher priority than manual override so the operator
  // always sees the motor is running, regardless of any SET_LED command in effect.
  if (jobState == JOB_BUSY) { COLOR_BLUE(); return; }

  // Manual LED override — run blink engine if active, otherwise hold solid colour.
  // Note: getStableId() calls setColor(0,0,0) to suppress PWM noise during ID reads.
  // For solid mode we must re-apply the override colour every iteration so that brief
  // blank is immediately corrected.  setColor()'s cache prevents redundant analogWrite
  // calls when the colour hasn't changed.
  if (ledManualOverride) {
    if (ledBlinkActive) {
      unsigned long now      = millis();
      unsigned long interval = ledBlinkIsOn ? ledBlinkOnMs : ledBlinkOffMs;
      if (now - lastLedBlinkMs >= interval) {
        lastLedBlinkMs = now;
        ledBlinkIsOn   = !ledBlinkIsOn;
        if (ledBlinkIsOn) { applyLedColor(ledOverrideColor); }
        else              { COLOR_OFF(); }
      }
    } else {
      // Solid override: always re-apply so getStableId()'s brief blank is corrected.
      applyLedColor(ledOverrideColor);
    }
    return;
  }

  // ID status
  switch (getIdStatus()) {
    case ID_MATCH:
      COLOR_GREEN();
      break;
    case ID_MISMATCH:
      COLOR_RED();
      break;
    case ID_NOT_FOUND: {
      unsigned long now = millis();
      if (now - lastBlinkToggleMs >= LED_BLINK_INTERVAL_MS) {
        lastBlinkToggleMs = now;
        blinkOn = !blinkOn;
      }
      if (blinkOn) { COLOR_RED(); } else { COLOR_OFF(); }
      break;
    }
  }
}

// ── WiFi start (non-blocking, V7.2) ──────────────────────────────────────────
// Kicks off the WiFi association in the background and returns immediately.
// The status LED is NOT changed here — the caller has already set it to the
// correct ID-status colour (green/red) and we don't want to clobber that.
// loop() calls pollWifiService() every iteration to finish setup once
// WL_CONNECTED is detected, or abandon after WIFI_TIMEOUT_MS.
unsigned long wifiStartMs = 0;

void startWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);   // disable modem-sleep for lower OTA latency
  if (!WiFi.config(local_IP, gateway, subnet, primaryDNS, secondaryDNS)) {
    DPRINT("Static IP config failed, falling back to DHCP\n");
  }
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  wifiStartMs = millis();
  DPRINT("WiFi begin (non-blocking)\n");
}

// Called every loop() iteration.  Starts OTA + cmdServer the first time
// WL_CONNECTED is seen, or marks WiFi as permanently unavailable after timeout.
void pollWifiService() {
  if (wifiServiceStarted) return;          // already up — nothing to do
  if (WiFi.status() == WL_CONNECTED) {
    setupOta();
    cmdServer.begin();
    wifiServiceStarted = true;
    DPRINT("WIFI_CONNECTED_HARD_%d_IP_%s\n", MY_ID, WiFi.localIP().toString().c_str());
  } else if (millis() - wifiStartMs >= WIFI_TIMEOUT_MS) {
    wifiServiceStarted = true;             // give up; flag prevents further polling
    DPRINT("WIFI_TIMEOUT_HARD_%d\n", MY_ID);
  }
}

// ── OTA setup ─────────────────────────────────────────────────────────────────
// Hostname "dispenser-<HARD_ID>" lets you push firmware to a specific unit by
// name (Arduino IDE network port, or espota.py -h dispenser-86).
void setupOta() {
  String hostname = "dispenser-" + String(MY_ID);
  ArduinoOTA.setHostname(hostname.c_str());
  ArduinoOTA.setPassword(OTA_PASSWORD);

  ArduinoOTA.onStart([]() {
    // Stop motor immediately — OTA ends in a reboot anyway
    digitalWrite(MOTOR_PIN, LOW);
    jobState      = JOB_IDLE;
    otaInProgress = true;
    COLOR_WHITE();
    Serial.printf("OTA_START_HARD_%d\n", MY_ID);
  });

  ArduinoOTA.onEnd([]() {
    // Board reboots automatically after this callback
    COLOR_GREEN();
    Serial.printf("OTA_DONE_HARD_%d\n", MY_ID);
  });

  ArduinoOTA.onProgress([](unsigned int progress, unsigned int total) {
    // Keep LED white; progress percentage visible in Arduino IDE
    COLOR_WHITE();
    DPRINT("OTA progress: %u%%\n", progress * 100 / total);
  });

  ArduinoOTA.onError([](ota_error_t error) {
    otaInProgress = false;
    COLOR_ORANGE();
    Serial.printf("OTA_ERROR_HARD_%d_CODE_%d\n", MY_ID, (int)error);
  });

  ArduinoOTA.begin();
}

// ── Mismatch alert (Methods A & B) ───────────────────────────────────────────
// Unsolicited, so it's broadcast on both channels regardless of which one
// triggered it — the RS-485 bus (Serial) and the WiFi command client (if any).
void sendMismatchAlert() {
  String msg = "ALERT_MISMATCH_HARD_" + String(MY_ID) + "_BOARD_" + String(boardID);
  Serial.println(msg);
  if (wifiCmdClient && wifiCmdClient.connected()) {
    wifiCmdClient.println(msg);
  }
  DPRINT("-> %s\n", msg.c_str());
}

// ── Background ID polling with change detection ───────────────────────────────
const unsigned long ID_POLL_INTERVAL_MS = 500;
const int           ID_CONFIRM_COUNT    = 3;
unsigned long        lastIdPollMs        = 0;
int                   pendingId           = -1;
int                   pendingCount        = 0;

void pollBoardId() {
  if (jobState == JOB_BUSY) return;

  unsigned long now = millis();
  if (now - lastIdPollMs < ID_POLL_INTERVAL_MS) return;
  lastIdPollMs = now;

  int reading = getStableId();
  DPRINT("ID poll: reading=%d pending=%d(x%d) boardID=%d\n",
         reading, pendingId, pendingCount, boardID);

  if (reading == pendingId) {
    pendingCount++;
  } else {
    pendingId    = reading;
    pendingCount = 1;
  }

  if (pendingCount >= ID_CONFIRM_COUNT) {
    boardID = pendingId;
    int newStatus = getIdStatus();
    if (newStatus != prevIdStatus) {
      prevIdStatus = newStatus;
      if (newStatus == ID_MISMATCH) {
        sendMismatchAlert();  // Method A: change-detection alert
      }
    }
  }
}

// ── Full unit reset ───────────────────────────────────────────────────────────
void fullReset() {
  digitalWrite(MOTOR_PIN, LOW);
  jobState   = JOB_IDLE;
  targetQty  = 0;
  resultQty  = 0;
  pillCount  = 0;
  lastTrigUs = 0;
  idSource          = USE_HARD_ID;
  ledManualOverride = false;
  ledBlinkActive    = false;
  readBoardIdFromHardware();
  prevIdStatus = getIdStatus();
}

// ── Setup ─────────────────────────────────────────────────────────────────────
void setup() {
  Serial.begin(BAUD_RATE);

  pinMode(MOTOR_PIN,    OUTPUT); digitalWrite(MOTOR_PIN, LOW);
  pinMode(SENSOR_PIN,   INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(SENSOR_PIN), sensorISR, FALLING);

  pinMode(LATCH_PIN_0,  OUTPUT); digitalWrite(LATCH_PIN_0, LOW);
  pinMode(LATCH_PIN_1,  OUTPUT); digitalWrite(LATCH_PIN_1, LOW);
  pinMode(LATCH_PIN_2,  OUTPUT); digitalWrite(LATCH_PIN_2, LOW);
  pinMode(LOW_BYTE_CS,  OUTPUT); digitalWrite(LOW_BYTE_CS,  HIGH);
  pinMode(HIGH_BYTE_CS, OUTPUT); digitalWrite(HIGH_BYTE_CS, HIGH);
  pinMode(DATA_PIN,     INPUT_PULLUP);

  pinMode(RGB_RED_PIN,   OUTPUT);
  pinMode(RGB_GREEN_PIN, OUTPUT);
  pinMode(RGB_BLUE_PIN,  OUTPUT);
  COLOR_OFF();
  ledSelfTest();

  // Read hardware board ID, then show the correct status LED immediately.
  // V7.2: WiFi is started non-blocking AFTER the LED is set so the green/red
  // colour appears as fast as possible — no more waiting for WiFi to associate
  // before the user can see whether the ID board is correct.
  readBoardIdFromHardware();
  prevIdStatus = getIdStatus();
  updateStatusLed();   // ← green/red visible here, within ~800 ms of power-on

  // Kick off WiFi association in the background; OTA + cmdServer will be
  // started by pollWifiService() in loop() once WL_CONNECTED is seen.
  startWifi();

  // Boot message — debug-only now (not sent over Serial in normal operation,
  // so the master doesn't see unsolicited boot noise on the line).
  if (checkIdMatch()) {
    DPRINT("Initializing Dispenser V7.5 (%s). HARD_ID=%d BOARD_ID=%d ID_MATCH ACTIVE_ID=%d SOURCE=HARD\n",
                  FIRMWARE_VERSION, MY_ID, boardID, activeId());
  } else {
    DPRINT("Initializing Dispenser V7.5 (%s). HARD_ID=%d BOARD_ID=%d ID_MISMATCH ACTIVE_ID=%d SOURCE=HARD\n",
                  FIRMWARE_VERSION, MY_ID, boardID, activeId());

    // Method A – Boot-time staggered alert
    delay((MY_ID % 100) * ALERT_STAGGER_MS);
    sendMismatchAlert();
  }
}

// ── Communication ─────────────────────────────────────────────────────────────

// Method B – Piggyback: append ALERT_MISMATCH after every response if mismatch
// Replies on whichever channel the command came in on (activeOutput is set by
// loop() to &Serial or &wifiCmdClient right before the command is handled).
void respond(const String& msg) {
  activeOutput->println(msg);
  DPRINT("-> %s\n", msg.c_str());
  if (!checkIdMatch()) {
    sendMismatchAlert();
  }
}

// Commands that change unit state (dispense, reset, change ID source).
// Blocked over WiFi — see isWriteCommand() below.
bool isWriteCommand(const String& cmd) {
  return cmd.startsWith("DISPENSE_") ||
         cmd.startsWith("RESET_D") ||
         cmd.startsWith("SET_ID_SOURCE_HARD_") ||
         cmd.startsWith("SET_ID_SOURCE_BOARD_");
}

// ── Command handling — shared by RS-485 (Serial) and the WiFi command socket ──
// Every branch calls respond(), which writes to whichever stream activeOutput
// currently points at (set by loop() right before this is called), so the
// full read-only command set works identically over either transport.
//
// fromWifi = true blocks any state-changing command (DISPENSE_/RESET_D/
// SET_ID_SOURCE_*) — WiFi is read-only by design so a unit can't be actuated
// remotely by anyone who reaches it over the network; only RS-485 (physically
// wired) can dispense, reset, or change ID source.
void handleCommand(const String& cmd, bool fromWifi) {

  if (fromWifi && isWriteCommand(cmd)) {
    respond("ERROR_READONLY_WIFI");
    return;
  }

  auto trailingId = [&](const String& s) -> int {
    int pos = s.lastIndexOf('_');
    if (pos == -1) return -1;
    return s.substring(pos + 1).toInt();
  };

  // SET_LED_<id>_<color>             solid override
  // SET_LED_<id>_<color>_<ms>        blink equal on=off=<ms>
  // SET_LED_<id>_<color>_<on>_<off>  blink unequal on/off in ms
  // SET_LED_<id>_NORMAL              release override, resume status routine
  if (cmd.startsWith("SET_LED_")) {
    // "SET_LED_" = 8 chars.  Rest: "<id>_<tail>" where tail may contain colour
    // and optional timing params separated by underscores.
    String rest = cmd.substring(8);
    int    sep  = rest.indexOf('_');
    if (sep == -1) return;
    int    reqID = rest.substring(0, sep).toInt();
    if (reqID != activeId()) return;
    String tail = rest.substring(sep + 1);   // "RED" / "NORMAL" / "RED_500" / "RED_200_800"

    // ── NORMAL: release override ─────────────────────────────────────────
    if (tail == "NORMAL") {
      ledManualOverride = false;
      ledBlinkActive    = false;
      respond("ACK_LED_" + String(activeId()) + "_NORMAL");
      return;
    }

    // ── Parse colour (first token) and optional timing params ────────────
    int    colorEnd = tail.indexOf('_');
    String color    = (colorEnd == -1) ? tail : tail.substring(0, colorEnd);
    String params   = (colorEnd == -1) ? ""   : tail.substring(colorEnd + 1);

    if (!isValidLedColor(color)) {
      respond("ERROR_UNKNOWN_COLOR_" + String(activeId()));
      return;
    }

    // ── Parse timing ─────────────────────────────────────────────────────
    ledBlinkActive = false;
    if (params.length() > 0) {
      int           timeSep = params.indexOf('_');
      unsigned long onMs, offMs;
      if (timeSep == -1) {
        // Equal on/off: SET_LED_<id>_<color>_<ms>
        onMs  = (unsigned long)params.toInt();
        offMs = onMs;
      } else {
        // Unequal: SET_LED_<id>_<color>_<on>_<off>
        onMs  = (unsigned long)params.substring(0, timeSep).toInt();
        offMs = (unsigned long)params.substring(timeSep + 1).toInt();
      }
      if (onMs == 0 || offMs == 0) {
        respond("ERROR_INVALID_TIME_" + String(activeId()));
        return;
      }
      ledBlinkOnMs   = onMs;
      ledBlinkOffMs  = offMs;
      ledBlinkActive = true;
      ledBlinkIsOn   = true;       // start in ON phase
      lastLedBlinkMs = millis();
    }

    // ── Apply colour and latch override ──────────────────────────────────
    ledOverrideColor  = color;
    ledManualOverride = true;
    applyLedColor(color);          // show immediately (also starts ON phase of blink)

    // Build echo response matching the command format
    String resp = "ACK_LED_" + String(activeId()) + "_" + color;
    if (ledBlinkActive) {
      resp += "_" + String(ledBlinkOnMs);
      if (ledBlinkOnMs != ledBlinkOffMs) resp += "_" + String(ledBlinkOffMs);
    }
    respond(resp);
    return;
  }

  // ── Method C: SCAN_MISMATCH broadcast ────────────────────────────────────
  if (cmd == "SCAN_MISMATCH") {
    if (!checkIdMatch()) {
      delay((MY_ID % 100) * ALERT_STAGGER_MS);
      String msg = "MISMATCH_REPORT_HARD_" + String(MY_ID) + "_BOARD_" + String(boardID);
      activeOutput->println(msg);
      DPRINT("-> %s\n", msg.c_str());
    }
    return;
  }

  // GET_WIFI_STATUS_<id>  →  WIFI_CONNECTED_<id>_IP_<ip>  or  WIFI_DISCONNECTED_<id>
  if (cmd.startsWith("GET_WIFI_STATUS_")) {
    if (trailingId(cmd) != activeId()) return;
    if (WiFi.status() == WL_CONNECTED) {
      respond("WIFI_CONNECTED_" + String(activeId()) + "_IP_" + WiFi.localIP().toString());
    } else {
      respond("WIFI_DISCONNECTED_" + String(activeId()));
    }
    return;
  }

  // PING_<id>  →  ONLINE_<id>_VER_<version>
  if (cmd.startsWith("PING_")) {
    if (trailingId(cmd) == activeId())
      respond("ONLINE_" + String(activeId()) + "_VER_" + FIRMWARE_VERSION);
    return;
  }

  // GET_VERSION_<id>  →  VERSION_<id>_<version>
  if (cmd.startsWith("GET_VERSION_")) {
    if (trailingId(cmd) != activeId()) return;
    respond("VERSION_" + String(activeId()) + "_" + FIRMWARE_VERSION);
    return;
  }

  // STATUS_D<id>  →  STATUS_D<id>_IDLE / BUSY_<n>/<total> / DONE_<count> / ERROR
  if (cmd.startsWith("STATUS_D")) {
    int id = cmd.substring(8).toInt();
    if (id != activeId()) return;
    String base = "STATUS_D" + String(activeId()) + "_";
    switch (jobState) {
      case JOB_IDLE:  respond(base + "IDLE");  break;
      case JOB_BUSY:  respond(base + "BUSY_" + String(pillCount) + "/" + String(targetQty)); break;
      case JOB_DONE:  respond(base + "DONE_" + String(resultQty)); break;
      case JOB_ERROR: respond(base + "ERROR"); break;
    }
    return;
  }

  // DISPENSE_<id>_<qty>  →  ACK_DISPENSE_<id>_<qty>
  if (cmd.startsWith("DISPENSE_")) {
    int first  = cmd.indexOf('_');
    int second = cmd.indexOf('_', first + 1);
    if (first == -1 || second == -1) return;
    int reqID  = cmd.substring(first + 1, second).toInt();
    int reqQty = cmd.substring(second + 1).toInt();
    if (reqID != activeId()) return;
    if (jobState == JOB_BUSY) {
      respond("ERROR_BUSY");
      return;
    }
    targetQty  = reqQty;
    pillCount  = 0;
    lastTrigUs = micros();
    jobState   = JOB_BUSY;
    digitalWrite(MOTOR_PIN, HIGH);
    respond("ACK_DISPENSE_" + String(activeId()) + "_" + String(reqQty));
    return;
  }

  // RESET_D<id>  →  RESET_DONE_<newActiveId>_BOARD_<boardId>_MATCH / _MISMATCH
  if (cmd.startsWith("RESET_D")) {
    if (cmd.substring(7).toInt() != activeId()) return;
    fullReset();
    String result = checkIdMatch() ? "MATCH" : "MISMATCH";
    respond("RESET_DONE_" + String(activeId()) + "_BOARD_" + String(boardID) + "_" + result);
    return;
  }

  // CHECK_ID_<id>  →  ID_MATCH_<id>  or  ID_MISMATCH_HARD_<hard>_BOARD_<board>
  if (cmd.startsWith("CHECK_ID_")) {
    if (trailingId(cmd) != activeId()) return;
    if (checkIdMatch()) {
      respond("ID_MATCH_" + String(MY_ID));
    } else {
      respond("ID_MISMATCH_HARD_" + String(MY_ID) + "_BOARD_" + String(boardID));
    }
    return;
  }

  // GET_BOARD_ID_<id>  →  BOARD_ID_<id>_<boardID>
  if (cmd.startsWith("GET_BOARD_ID_")) {
    if (trailingId(cmd) != activeId()) return;
    respond("BOARD_ID_" + String(activeId()) + "_" + String(boardID));
    return;
  }

  // GET_ID_SOURCE_<id>  →  ID_SOURCE_HARD_<id>  or  ID_SOURCE_BOARD_<id>
  if (cmd.startsWith("GET_ID_SOURCE_")) {
    if (trailingId(cmd) != activeId()) return;
    if (idSource == USE_HARD_ID) {
      respond("ID_SOURCE_HARD_" + String(activeId()));
    } else {
      respond("ID_SOURCE_BOARD_" + String(activeId()));
    }
    return;
  }

  // SET_ID_SOURCE_HARD_<id>  →  ID_SOURCE_SET_HARD_<newActiveId>
  if (cmd.startsWith("SET_ID_SOURCE_HARD_")) {
    if (trailingId(cmd) != activeId()) return;
    idSource = USE_HARD_ID;
    respond("ID_SOURCE_SET_HARD_" + String(activeId()));
    return;
  }

  // SET_ID_SOURCE_BOARD_<id>  →  ID_SOURCE_SET_BOARD_<newActiveId>
  if (cmd.startsWith("SET_ID_SOURCE_BOARD_")) {
    if (trailingId(cmd) != activeId()) return;
    idSource = USE_BOARD_ID;
    respond("ID_SOURCE_SET_BOARD_" + String(activeId()));
    return;
  }
}

// ── Main loop ─────────────────────────────────────────────────────────────────

void loop() {

  // ── WiFi OTA handler — must be first ─────────────────────────────────────
  // ArduinoOTA.handle() is non-blocking when no update is pending.
  // When an update arrives it cooperatively processes data chunks until done.
  // otaInProgress suspends all normal work during the transfer.
  ArduinoOTA.handle();
  if (otaInProgress) return;

  // ── Finish WiFi/OTA startup in the background (V7.2 non-blocking) ──────────
  pollWifiService();

  // ── Accept a new WiFi command-socket connection (one client at a time) ────
  if (WiFi.status() == WL_CONNECTED) {
    WiFiClient incoming = cmdServer.available();
    if (incoming) {
      if (wifiCmdClient && wifiCmdClient.connected()) {
        wifiCmdClient.stop();  // replace whoever was connected before
      }
      wifiCmdClient = incoming;
      DPRINT("WiFi cmd client connected: %s\n", wifiCmdClient.remoteIP().toString().c_str());
    }
  }

  // ── Keep ID status fresh and LED up to date ───────────────────────────────
  pollBoardId();
  updateStatusLed();

  // ── Check if in-progress job has finished ─────────────────────────────────
  if (jobState == JOB_BUSY && pillCount >= targetQty) {
    digitalWrite(MOTOR_PIN, LOW);
    resultQty = pillCount;
    jobState  = JOB_DONE;
    DPRINT("Job done: dispensed %d pills\n", resultQty);
  }

  // ── Process incoming commands — RS-485 (Serial) ────────────────────────────
  if (Serial.available()) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd.length() > 0) {
      DPRINT("<- %s (serial)\n", cmd.c_str());
      activeOutput = &Serial;
      handleCommand(cmd, false);
    }
  }

  // ── Process incoming commands — WiFi ───────────────────────────────────────
  if (wifiCmdClient && wifiCmdClient.connected() && wifiCmdClient.available()) {
    String cmd = wifiCmdClient.readStringUntil('\n');
    cmd.trim();
    if (cmd.length() > 0) {
      DPRINT("<- %s (wifi)\n", cmd.c_str());
      activeOutput = &wifiCmdClient;
      handleCommand(cmd, true);
    }
  }
}
