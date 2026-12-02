/*
 * ESP32-C3 Mini RS-485 Web Tester & Relay Controller
 * --------------------------------------------------
 * - Web UI hosted at: http://esp-control.local (mDNS)
 * - RS-485 UART:      RX = GPIO 20, TX = GPIO 21 (9600 baud, 8N1)
 * - Power Relay:      GPIO 10 (Power ON / Power OFF buttons on webpage)
 * - Multi-Board Ping: Pings board ranges (e.g. "1-20" or "1,2,5-10") via
 *                     PING_<id> -> ONLINE_<id>_VER_<version>
 *
 * Arduino IDE Board Settings (ESP32-C3):
 *   Board:            "ESP32C3 Dev Module" (or your ESP32-C3 Mini board)
 *   USB CDC On Boot:  "Enabled" (for USB Serial Monitor logs)
 */

#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>
#include "ping_types.h"

// ==================== USER CONFIGURATION ====================
const char* WIFI_SSID     = "2.4G_TREEMAN";
const char* WIFI_PASSWORD = "Treeman2019";
const char* MDNS_HOSTNAME = "esp-control";  // Accessible at http://esp-control.local

// Hardware Pins (ESP32-C3 Mini)
#define RS485_RX_PIN      20
#define RS485_TX_PIN      21
#define RS485_BAUD        9600
// Set to a GPIO number if your RS-485 module has a manual DE/RE pin; -1 for auto-direction modules
#define RS485_DE_PIN      -1

#define RELAY_PIN         10
// Set to true if your relay module is active-LOW (LOW = ON, HIGH = OFF)
#define RELAY_ACTIVE_LOW  false
// ============================================================

HardwareSerial RS485Serial(1);
WebServer server(80);

bool relayState = false;

// ── Relay Control ─────────────────────────────────────────────────────────────
void setRelayPower(bool on) {
  relayState = on;
  uint8_t level;
  if (RELAY_ACTIVE_LOW) {
    level = on ? LOW : HIGH;
  } else {
    level = on ? HIGH : LOW;
  }
  digitalWrite(RELAY_PIN, level);
  Serial.printf("[RELAY] Pin %d -> %s (GPIO %s)\n",
                RELAY_PIN,
                on ? "ON" : "OFF",
                level == HIGH ? "HIGH" : "LOW");
}

// ── JSON Escaping Helper ──────────────────────────────────────────────────────
String jsonEscape(const String& s) {
  String out;
  out.reserve(s.length() + 8);
  for (size_t i = 0; i < s.length(); i++) {
    char c = s.charAt(i);
    if (c == '\"') out += "\\\"";
    else if (c == '\\') out += "\\\\";
    else if (c == '\n') out += "\\n";
    else if (c == '\r') out += "\\r";
    else if (c == '\t') out += "\\t";
    else if ((uint8_t)c >= 0x20) out += c;
  }
  return out;
}

// ── RS-485 Ping Helper ────────────────────────────────────────────────────────
void rs485SetTx(bool tx) {
  if (RS485_DE_PIN >= 0) {
    digitalWrite(RS485_DE_PIN, tx ? HIGH : LOW);
  }
}

void rs485FlushInput() {
  while (RS485Serial.available() > 0) {
    RS485Serial.read();
  }
}

PingOutcome pingBoardRS485(int boardId, unsigned long timeoutMs, int maxRetries) {
  PingOutcome res;
  res.ok = false;
  res.version = "";
  res.raw = "";
  res.mismatch = "";
  res.latencyMs = 0;
  res.attempts = 0;

  String cmd = "PING_" + String(boardId);
  String prefix = "ONLINE_" + String(boardId) + "_VER_";

  for (int attempt = 1; attempt <= maxRetries; attempt++) {
    res.attempts = attempt;
    if (attempt > 1) {
      delay(80);
    }

    rs485FlushInput();

    unsigned long tStart = millis();
    rs485SetTx(true);
    // Leading newline clears any residual noise in the target's Serial buffer
    RS485Serial.print("\n");
    RS485Serial.print(cmd);
    RS485Serial.print("\n");
    RS485Serial.flush();
    delay(2);
    rs485SetTx(false);

    String collected = "";
    String lineBuf = "";
    bool matched = false;
    unsigned long graceDeadline = 0;

    while ((millis() - tStart) < timeoutMs) {
      while (RS485Serial.available() > 0) {
        char c = (char)RS485Serial.read();
        if (c == '\r') continue;
        if (c == '\n') {
          lineBuf.trim();
          if (lineBuf.length() > 0) {
            if (collected.length() > 0) collected += " | ";
            collected += lineBuf;

            int idx = lineBuf.indexOf(prefix);
            if (idx >= 0) {
              String ver = lineBuf.substring(idx + prefix.length());
              ver.trim();
              if (ver.length() > 0) {
                res.ok = true;
                res.version = ver;
                res.latencyMs = millis() - tStart;
                matched = true;
                graceDeadline = millis() + 25; // Brief window for trailing ALERT_MISMATCH
              }
            }
            int mmIdx = lineBuf.indexOf("ALERT_MISMATCH_");
            if (mmIdx >= 0) {
              res.mismatch = lineBuf.substring(mmIdx);
            }
          }
          lineBuf = "";
        } else {
          lineBuf += c;
        }
      }

      if (matched && millis() >= graceDeadline) {
        break;
      }
      delay(1);
    }

    // Handle any partial line left without trailing newline
    lineBuf.trim();
    if (lineBuf.length() > 0) {
      if (collected.length() > 0) collected += " | ";
      collected += lineBuf;
      int idx = lineBuf.indexOf(prefix);
      if (idx >= 0 && !matched) {
        String ver = lineBuf.substring(idx + prefix.length());
        ver.trim();
        if (ver.length() > 0) {
          res.ok = true;
          res.version = ver;
          res.latencyMs = millis() - tStart;
          matched = true;
        }
      }
      int mmIdx = lineBuf.indexOf("ALERT_MISMATCH_");
      if (mmIdx >= 0) {
        res.mismatch = lineBuf.substring(mmIdx);
      }
    }

    res.raw = collected;
    if (matched) {
      return res;
    }
  }

  res.latencyMs = timeoutMs;
  if (res.raw.length() == 0) {
    res.raw = "Timeout (no response)";
  }
  return res;
}

// ── Web UI HTML ───────────────────────────────────────────────────────────────
const char INDEX_HTML[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>ESP32-C3 RS-485 Board Tester</title>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --green: #22c55e;
      --red: #ef4444;
      --blue: #3b82f6;
      --amber: #f59e0b;
    }
    * { box-sizing: border-box; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }
    body { margin: 0; padding: 20px; background: var(--bg); color: var(--text); }
    .container { max-width: 960px; margin: 0 auto; display: grid; gap: 16px; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
    h1 { margin: 0 0 6px; font-size: 1.35rem; }
    h2 { margin: 0 0 12px; font-size: 1.05rem; color: #cbd5e1; }
    .sub { color: var(--muted); font-size: 0.88rem; }
    .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    .badge {
      display: inline-block; padding: 4px 10px; border-radius: 999px;
      font-size: 0.82rem; font-weight: 600;
    }
    .badge-on { background: rgba(34, 197, 94, 0.2); color: #4ade80; border: 1px solid #22c55e; }
    .badge-off { background: rgba(239, 68, 68, 0.2); color: #f87171; border: 1px solid #ef4444; }
    .badge-pass { background: rgba(34, 197, 94, 0.18); color: #4ade80; }
    .badge-fail { background: rgba(239, 68, 68, 0.18); color: #f87171; }
    .badge-warn { background: rgba(245, 158, 11, 0.2); color: #fbbf24; }
    button {
      border: none; border-radius: 8px; padding: 10px 16px; font-size: 0.92rem;
      font-weight: 600; cursor: pointer; color: #fff; transition: opacity .15s;
    }
    button:hover:not(:disabled) { opacity: 0.9; }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .btn-on { background: #16a34a; }
    .btn-off { background: #dc2626; }
    .btn-ping { background: #2563eb; }
    .btn-stop { background: #d97706; }
    .btn-clear { background: #475569; }
    label { font-size: 0.85rem; color: var(--muted); display: flex; flex-direction: column; gap: 4px; }
    input[type="text"], input[type="number"] {
      background: #0f172a; color: var(--text); border: 1px solid var(--border);
      border-radius: 6px; padding: 8px 10px; font-size: 0.92rem;
    }
    table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 0.88rem; }
    th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }
    th { color: var(--muted); font-weight: 600; }
    .stats { display: flex; gap: 16px; font-size: 0.9rem; margin-top: 8px; }
    pre {
      background: #0b1120; border: 1px solid var(--border); border-radius: 8px;
      padding: 10px; margin: 0; max-height: 180px; overflow-y: auto;
      font-size: 0.8rem; color: #cbd5e1; white-space: pre-wrap;
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="card">
      <h1>ESP32-C3 RS-485 Board Tester</h1>
      <div class="sub">Host: <b>esp-control.local</b> &bull; UART RS-485: GPIO20 (RX) / GPIO21 (TX) @ 9600 &bull; Relay: GPIO10</div>
    </div>

    <!-- Power Control Card -->
    <div class="card">
      <h2>Board Power (Relay Pin 10)</h2>
      <div class="row">
        <button class="btn-on" onclick="setPower('on')">Power ON</button>
        <button class="btn-off" onclick="setPower('off')">Power OFF</button>
        <span>Status: <span id="powerBadge" class="badge badge-off">OFF</span></span>
      </div>
    </div>

    <!-- Multi-Board Ping Card -->
    <div class="card">
      <h2>Multi-Board RS-485 Ping</h2>
      <div class="row" style="margin-bottom: 12px;">
        <label>Board ID Range
          <input id="rangeInput" type="text" value="1-20" placeholder="e.g. 1-20 or 1,2,5-10" style="width: 200px;">
        </label>
        <label>Timeout (ms)
          <input id="timeoutInput" type="number" value="400" min="100" max="5000" style="width: 110px;">
        </label>
        <label>Retries
          <input id="retriesInput" type="number" value="2" min="1" max="5" style="width: 90px;">
        </label>
      </div>
      <div class="row">
        <button id="btnPing" class="btn-ping" onclick="startPing()">Ping Boards</button>
        <button id="btnStop" class="btn-stop" onclick="stopPing()" disabled>Stop</button>
        <button class="btn-clear" onclick="clearResults()">Clear Table</button>
      </div>

      <div class="stats">
        <span>Total: <b id="statTotal">0</b></span>
        <span style="color:#4ade80;">Pass: <b id="statPass">0</b></span>
        <span style="color:#f87171;">Fail: <b id="statFail">0</b></span>
      </div>

      <table>
        <thead>
          <tr>
            <th>ID</th>
            <th>Status</th>
            <th>Version</th>
            <th>Latency</th>
            <th>Attempts</th>
            <th>Response / Notes</th>
          </tr>
        </thead>
        <tbody id="resultBody"></tbody>
      </table>
    </div>

    <!-- Live Log Card -->
    <div class="card">
      <h2>Activity Log</h2>
      <pre id="logBox"></pre>
    </div>
  </div>

  <script>
    let stopRequested = false;

    function log(msg) {
      const box = document.getElementById('logBox');
      const ts = new Date().toLocaleTimeString();
      box.textContent += `[${ts}] ${msg}\n`;
      box.scrollTop = box.scrollHeight;
    }

    function updatePowerBadge(isOn) {
      const badge = document.getElementById('powerBadge');
      badge.textContent = isOn ? 'ON' : 'OFF';
      badge.className = 'badge ' + (isOn ? 'badge-on' : 'badge-off');
    }

    async function refreshStatus() {
      try {
        const r = await fetch('/api/status');
        const data = await r.json();
        updatePowerBadge(!!data.power);
      } catch (e) {
        log('Status error: ' + e);
      }
    }

    async function setPower(state) {
      try {
        const r = await fetch(`/api/power?state=${state}`, { method: 'POST' });
        const data = await r.json();
        updatePowerBadge(!!data.power);
        log(`Relay Power -> ${data.power ? 'ON' : 'OFF'}`);
      } catch (e) {
        log('Power control failed: ' + e);
      }
    }

    function parseIdRange(str) {
      const ids = new Set();
      const parts = str.replace(/\s+/g, ',').split(',');
      for (const raw of parts) {
        const p = raw.trim();
        if (!p) continue;
        if (p.includes('-')) {
          const [a, b] = p.split('-');
          if (/^\d+$/.test(a) && /^\d+$/.test(b)) {
            const s = parseInt(a, 10), e = parseInt(b, 10);
            const lo = Math.min(s, e), hi = Math.max(s, e);
            for (let i = lo; i <= hi; i++) ids.add(i);
          }
        } else if (/^\d+$/.test(p)) {
          ids.add(parseInt(p, 10));
        }
      }
      return Array.from(ids).sort((a, b) => a - b);
    }

    function clearResults() {
      document.getElementById('resultBody').innerHTML = '';
      document.getElementById('statTotal').textContent = '0';
      document.getElementById('statPass').textContent = '0';
      document.getElementById('statFail').textContent = '0';
    }

    function stopPing() {
      stopRequested = true;
      log('Stop requested by user...');
    }

    async function startPing() {
      const ids = parseIdRange(document.getElementById('rangeInput').value);
      if (ids.length === 0) {
        alert('Please enter a valid ID range, e.g. 1-20 or 1,2,5-10');
        return;
      }

      const timeout = parseInt(document.getElementById('timeoutInput').value, 10) || 400;
      const retries = parseInt(document.getElementById('retriesInput').value, 10) || 2;

      clearResults();
      stopRequested = false;
      document.getElementById('btnPing').disabled = true;
      document.getElementById('btnStop').disabled = false;
      document.getElementById('statTotal').textContent = String(ids.length);

      let passCount = 0;
      let failCount = 0;
      const tbody = document.getElementById('resultBody');

      log(`Starting ping scan for ${ids.length} board(s): [${ids.join(', ')}]`);

      for (const id of ids) {
        if (stopRequested) break;

        try {
          const r = await fetch(`/api/ping?id=${id}&timeout=${timeout}&retries=${retries}`);
          const d = await r.json();

          if (d.ok) passCount++;
          else failCount++;

          document.getElementById('statPass').textContent = String(passCount);
          document.getElementById('statFail').textContent = String(failCount);

          const tr = document.createElement('tr');
          const statusBadge = d.ok
            ? '<span class="badge badge-pass">PASS</span>'
            : '<span class="badge badge-fail">FAIL</span>';
          const notes = d.mismatch
            ? `<span class="badge badge-warn">${d.mismatch}</span> ${d.raw}`
            : d.raw;

          tr.innerHTML = `
            <td><b>${d.id}</b></td>
            <td>${statusBadge}</td>
            <td>${d.version || '-'}</td>
            <td>${d.latency_ms} ms</td>
            <td>${d.attempts}</td>
            <td>${notes}</td>
          `;
          tbody.appendChild(tr);

          log(`PING_${d.id} -> ${d.ok ? 'PASS (' + d.version + ', ' + d.latency_ms + 'ms)' : 'FAIL (' + d.raw + ')'}`);
        } catch (e) {
          failCount++;
          document.getElementById('statFail').textContent = String(failCount);
          log(`PING_${id} request error: ${e}`);
        }
      }

      document.getElementById('btnPing').disabled = false;
      document.getElementById('btnStop').disabled = true;
      log(stopRequested ? 'Ping scan stopped.' : `Ping scan complete. Pass=${passCount}, Fail=${failCount}`);
    }

    refreshStatus();
  </script>
</body>
</html>
)rawliteral";

// ── HTTP Handlers ─────────────────────────────────────────────────────────────
void handleRoot() {
  server.send_P(200, "text/html", INDEX_HTML);
}

void handleStatus() {
  String json = "{";
  json += "\"power\":" + String(relayState ? "true" : "false") + ",";
  json += "\"ip\":\"" + WiFi.localIP().toString() + "\",";
  json += "\"hostname\":\"" + String(MDNS_HOSTNAME) + ".local\",";
  json += "\"rssi\":" + String(WiFi.RSSI());
  json += "}";
  server.send(200, "application/json", json);
}

void handlePower() {
  if (!server.hasArg("state")) {
    server.send(400, "application/json", "{\"error\":\"Missing state=on|off\"}");
    return;
  }
  String state = server.arg("state");
  state.toLowerCase();
  if (state == "on" || state == "1" || state == "true") {
    setRelayPower(true);
  } else if (state == "off" || state == "0" || state == "false") {
    setRelayPower(false);
  } else {
    server.send(400, "application/json", "{\"error\":\"Invalid state, use on or off\"}");
    return;
  }

  String json = "{\"power\":" + String(relayState ? "true" : "false") + "}";
  server.send(200, "application/json", json);
}

void handlePing() {
  if (!server.hasArg("id")) {
    server.send(400, "application/json", "{\"error\":\"Missing id parameter\"}");
    return;
  }
  int boardId = server.arg("id").toInt();
  unsigned long timeoutMs = server.hasArg("timeout") ? (unsigned long)server.arg("timeout").toInt() : 400;
  int retries = server.hasArg("retries") ? server.arg("retries").toInt() : 2;

  if (timeoutMs < 50) timeoutMs = 50;
  if (timeoutMs > 5000) timeoutMs = 5000;
  if (retries < 1) retries = 1;
  if (retries > 5) retries = 5;

  PingOutcome res = pingBoardRS485(boardId, timeoutMs, retries);

  String json = "{";
  json += "\"id\":" + String(boardId) + ",";
  json += "\"ok\":" + String(res.ok ? "true" : "false") + ",";
  json += "\"version\":\"" + jsonEscape(res.version) + "\",";
  json += "\"latency_ms\":" + String(res.latencyMs) + ",";
  json += "\"attempts\":" + String(res.attempts) + ",";
  json += "\"mismatch\":\"" + jsonEscape(res.mismatch) + "\",";
  json += "\"raw\":\"" + jsonEscape(res.raw) + "\"";
  json += "}";
  server.send(200, "application/json", json);
}

// ── Setup & Loop ──────────────────────────────────────────────────────────────
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\n=== ESP32-C3 Mini RS-485 Web Tester ===");

  // Relay pin setup (default OFF at boot)
  pinMode(RELAY_PIN, OUTPUT);
  setRelayPower(false);

  // Optional DE/RE pin setup
  if (RS485_DE_PIN >= 0) {
    pinMode(RS485_DE_PIN, OUTPUT);
    rs485SetTx(false);
  }

  // RS-485 UART on GPIO 20 (RX) and GPIO 21 (TX)
  RS485Serial.begin(RS485_BAUD, SERIAL_8N1, RS485_RX_PIN, RS485_TX_PIN);
  Serial.printf("[RS485] UART1 started at %d baud (RX=%d, TX=%d)\n",
                RS485_BAUD, RS485_RX_PIN, RS485_TX_PIN);

  // Connect to Wi-Fi
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.printf("[WiFi] Connecting to %s", WIFI_SSID);
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.printf("\n[WiFi] Connected! IP: %s\n", WiFi.localIP().toString().c_str());

  // Start mDNS at http://esp-control.local
  if (MDNS.begin(MDNS_HOSTNAME)) {
    MDNS.addService("http", "tcp", 80);
    Serial.printf("[mDNS] Started: http://%s.local\n", MDNS_HOSTNAME);
  } else {
    Serial.println("[mDNS] Failed to start mDNS responder");
  }

  // Start HTTP Web Server
  server.on("/", HTTP_GET, handleRoot);
  server.on("/api/status", HTTP_GET, handleStatus);
  server.on("/api/power", HTTP_ANY, handlePower);
  server.on("/api/ping", HTTP_GET, handlePing);
  server.begin();
  Serial.println("[HTTP] Web server started on port 80");
}

void loop() {
  server.handleClient();
}
