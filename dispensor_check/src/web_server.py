"""
Mobile-Friendly Web Server for ESP32 RS-485 Board Ping & Arduino Relay Power Control.

Architecture:
  Mobile Phone Browser  <--HTTP/LAN-->  PC (this Python web server)
                                           |-- USB-RS485  --> Dispenser Boards (PING_<id>)
                                           |-- USB-Serial --> Arduino Uno/Nano (Relay on Pin A5)
"""

import argparse
from collections import deque
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import socket
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

# Ensure sibling modules in src/ are importable regardless of working directory
SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from dispenser_protocol import RS485BusController
from mdns_service import (
    MDNSAdvertiser,
    normalize_mdns_hostname,
    select_mdns_ipv4_addresses,
)
from relay_controller import RelayController


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0">
  <title>Dispenser Power &amp; Ping Control</title>
  <style>
    :root {
      --bg: #0b1120;
      --card: #151f32;
      --card-alt: #0f172a;
      --border: #293548;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --green: #16a34a;
      --green-soft: rgba(34, 197, 94, 0.16);
      --green-text: #4ade80;
      --red: #dc2626;
      --red-soft: rgba(239, 68, 68, 0.16);
      --red-text: #f87171;
      --blue: #2563eb;
      --amber: #d97706;
      --slate: #475569;
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body {
      margin: 0;
      padding: 12px;
      background: var(--bg);
      color: var(--text);
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      line-height: 1.4;
    }
    .wrap { max-width: 640px; margin: 0 auto; display: grid; gap: 12px; }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 14px;
    }
    .header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    h1 { margin: 0; font-size: 1.15rem; }
    h2 { margin: 0 0 10px; font-size: 1rem; color: #cbd5e1; }
    .sub { color: var(--muted); font-size: 0.82rem; margin-top: 2px; }
    .pills { display: flex; gap: 6px; flex-wrap: wrap; }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.76rem;
      font-weight: 700;
      border: 1px solid var(--border);
      background: var(--card-alt);
      color: var(--muted);
    }
    .pill.ok { background: var(--green-soft); color: var(--green-text); border-color: #22c55e; }
    .pill.off { background: var(--red-soft); color: var(--red-text); border-color: #ef4444; }
    .power-banner {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 12px 14px;
      border-radius: 12px;
      border: 1px solid var(--border);
      background: var(--card-alt);
      margin-bottom: 12px;
    }
    .power-banner.on { background: var(--green-soft); border-color: #22c55e; }
    .power-banner.off { background: var(--red-soft); border-color: #ef4444; }
    .power-label { font-size: 0.85rem; color: var(--muted); }
    .power-value { font-size: 1.25rem; font-weight: 800; letter-spacing: 0.03em; }
    .power-banner.on .power-value { color: var(--green-text); }
    .power-banner.off .power-value { color: var(--red-text); }
    button {
      border: none;
      border-radius: 10px;
      min-height: 48px;
      padding: 10px 14px;
      font-size: 0.96rem;
      font-weight: 700;
      color: #fff;
      cursor: pointer;
      transition: transform 0.06s ease, opacity 0.15s ease;
    }
    button:active:not(:disabled) { transform: scale(0.98); }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .btn-toggle {
      width: 100%;
      min-height: 56px;
      font-size: 1.05rem;
      background: var(--blue);
      margin-bottom: 10px;
    }
    .btn-row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .btn-row-3 { display: grid; grid-template-columns: 2fr 1fr 1fr; gap: 8px; }
    .btn-on { background: var(--green); }
    .btn-off { background: var(--red); }
    .btn-ping { background: var(--blue); }
    .btn-stop { background: var(--amber); }
    .btn-muted { background: var(--slate); }
    .btn-sm { min-height: 40px; padding: 8px 12px; font-size: 0.86rem; }
    .field-grid { display: grid; grid-template-columns: 1fr; gap: 10px; margin-bottom: 10px; }
    .field-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    label {
      display: flex;
      flex-direction: column;
      gap: 4px;
      font-size: 0.82rem;
      color: var(--muted);
    }
    input, select {
      width: 100%;
      min-height: 44px;
      background: var(--card-alt);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      font-size: 0.95rem;
    }
    .stats {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
      margin: 12px 0 8px;
    }
    .stat-box {
      background: var(--card-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px;
      text-align: center;
      font-size: 0.8rem;
      color: var(--muted);
    }
    .stat-box b { display: block; font-size: 1.15rem; color: var(--text); margin-top: 2px; }
    .stat-box.pass b { color: var(--green-text); }
    .stat-box.fail b { color: var(--red-text); }
    .results { display: grid; gap: 8px; margin-top: 8px; }
    .res-item {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      padding: 10px 12px;
      border-radius: 10px;
      background: var(--card-alt);
      border: 1px solid var(--border);
    }
    .res-left { min-width: 0; }
    .res-title { font-weight: 700; font-size: 0.95rem; }
    .res-sub {
      font-size: 0.78rem;
      color: var(--muted);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      max-width: 240px;
    }
    .badge {
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 800;
      flex-shrink: 0;
    }
    .badge-pass { background: var(--green-soft); color: var(--green-text); }
    .badge-fail { background: var(--red-soft); color: var(--red-text); }
    details summary {
      cursor: pointer;
      font-weight: 700;
      font-size: 0.95rem;
      color: #cbd5e1;
      list-style: none;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    details summary::-webkit-details-marker { display: none; }
    .port-row {
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 8px;
      align-items: end;
      margin-top: 10px;
    }
    .device-box {
      margin-top: 10px;
      padding: 10px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--card-alt);
    }
    .device-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 8px;
      font-size: 0.88rem;
      font-weight: 700;
    }
    .device-controls {
      display: grid;
      grid-template-columns: 1fr 96px auto;
      gap: 8px;
      align-items: end;
    }
    @media (max-width: 480px) {
      .device-controls {
        grid-template-columns: 1fr 92px;
      }
      .device-controls button {
        grid-column: 1 / -1;
      }
    }
    pre {
      background: #070b14;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px;
      margin: 10px 0 0;
      max-height: 180px;
      overflow-y: auto;
      font-size: 0.76rem;
      color: #cbd5e1;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .err-msg {
      margin-top: 8px;
      padding: 8px 10px;
      border-radius: 8px;
      background: var(--red-soft);
      color: var(--red-text);
      font-size: 0.82rem;
      display: none;
    }
  </style>
</head>
<body>
  <div class="wrap">
    <!-- Header -->
    <div class="card">
      <div class="header">
        <div>
          <h1>Dispenser Control</h1>
          <div class="sub">Relay Pin A5 (Active-LOW) &bull; RS-485 Ping<span id="mdnsSub"></span></div>
        </div>
        <div class="pills">
          <span id="relayPill" class="pill off">Relay: --</span>
          <span id="rs485Pill" class="pill off">RS-485: --</span>
        </div>
      </div>
    </div>

    <!-- Connection Settings Card -->
    <div class="card">
      <details id="connDetails" open>
        <summary>
          <span>Serial Port Selection</span>
          <span class="sub">Arduino Relay &amp; RS-485</span>
        </summary>

        <div class="device-box">
          <div class="device-head">
            <span>1. Arduino Uno/Nano Relay (Pin A5)</span>
            <span id="relayConnBadge" class="pill off">Disconnected</span>
          </div>
          <div class="device-controls">
            <label>Serial Port
              <select id="relayPortSelect" onchange="syncConnectButtons()"></select>
            </label>
            <label>Baud
              <select id="relayBaudSelect" onchange="syncConnectButtons()">
                <option value="9600">9600</option>
                <option value="19200">19200</option>
                <option value="38400">38400</option>
                <option value="57600">57600</option>
                <option value="115200" selected>115200</option>
              </select>
            </label>
            <button id="btnConnRelay" class="btn-ping btn-sm" onclick="handleDeviceConnect('relay')">Connect</button>
          </div>
        </div>

        <div class="device-box">
          <div class="device-head">
            <span>2. USB-RS485 Dispenser Bus</span>
            <span id="rs485ConnBadge" class="pill off">Disconnected</span>
          </div>
          <div class="device-controls">
            <label>Serial Port
              <select id="rs485PortSelect" onchange="syncConnectButtons()"></select>
            </label>
            <label>Baud
              <select id="rs485BaudSelect" onchange="syncConnectButtons()">
                <option value="9600" selected>9600</option>
                <option value="19200">19200</option>
                <option value="38400">38400</option>
                <option value="57600">57600</option>
                <option value="115200">115200</option>
              </select>
            </label>
            <button id="btnConnRs485" class="btn-ping btn-sm" onclick="handleDeviceConnect('rs485')">Connect</button>
          </div>
        </div>

        <div style="margin-top: 10px;">
          <button class="btn-muted btn-sm" style="width:100%;" onclick="refreshPorts()">Refresh Serial Ports</button>
        </div>
        <div id="connErr" class="err-msg"></div>
      </details>
    </div>

    <!-- Power Relay Card -->
    <div class="card">
      <h2>Power Relay (Arduino Pin A5)</h2>
      <div id="powerBanner" class="power-banner">
        <div>
          <div class="power-label">Dispenser Power</div>
          <div id="powerText" class="power-value">DISCONNECTED</div>
        </div>
        <span id="relayPortTag" class="pill">--</span>
      </div>
      <button id="btnToggle" class="btn-toggle" onclick="sendPower('toggle')">Toggle Power ON / OFF</button>
      <div class="btn-row">
        <button id="btnOn" class="btn-on" onclick="sendPower('on')">Power ON</button>
        <button id="btnOff" class="btn-off" onclick="sendPower('off')">Power OFF</button>
      </div>
      <div id="powerErr" class="err-msg"></div>
    </div>

    <!-- Ping Card -->
    <div class="card">
      <h2>Board Ping (RS-485)</h2>
      <div class="field-grid">
        <label>Board ID or Range (e.g. 1, 1-10, 1,2,5-8)
          <input id="rangeInput" type="text" value="1-10" placeholder="e.g. 1 or 1-10">
        </label>
        <div class="field-2">
          <label>Timeout (ms)
            <input id="timeoutInput" type="number" inputmode="numeric" value="500" min="100" max="5000">
          </label>
          <label>Retries
            <input id="retriesInput" type="number" inputmode="numeric" value="2" min="1" max="5">
          </label>
        </div>
      </div>

      <div class="btn-row-3">
        <button id="btnPing" class="btn-ping" onclick="startPing()">Ping</button>
        <button id="btnStop" class="btn-stop" onclick="stopPing()" disabled>Stop</button>
        <button class="btn-muted" onclick="clearResults()">Clear</button>
      </div>
      <div id="pingErr" class="err-msg"></div>

      <div class="stats">
        <div class="stat-box">Total<b id="statTotal">0</b></div>
        <div class="stat-box pass">Pass<b id="statPass">0</b></div>
        <div class="stat-box fail">Fail<b id="statFail">0</b></div>
      </div>

      <div id="resultsList" class="results"></div>
    </div>

    <!-- Activity Log -->
    <div class="card">
      <details>
        <summary>
          <span>Activity Log</span>
          <span class="sub">Server &amp; Bus Events</span>
        </summary>
        <pre id="logBox"></pre>
      </details>
    </div>
  </div>

  <script>
    let stopRequested = false;
    let isPinging = false;
    let stateSnapshot = null;

    function showErr(id, msg) {
      const el = document.getElementById(id);
      if (!msg) {
        el.style.display = 'none';
        el.textContent = '';
      } else {
        el.style.display = 'block';
        el.textContent = msg;
      }
    }

    function appendClientLog(msg) {
      const box = document.getElementById('logBox');
      const ts = new Date().toLocaleTimeString();
      box.textContent += `[${ts}] ${msg}\n`;
      box.scrollTop = box.scrollHeight;
    }

    function applyStatus(data) {
      stateSnapshot = data;
      const relay = data.relay || {};
      const rs485 = data.rs485 || {};
      const mdnsSub = document.getElementById('mdnsSub');
      if (mdnsSub) {
        mdnsSub.textContent = data.mdns_url ? ` • ${data.mdns_url}` : '';
      }

      // Pills
      const relayPill = document.getElementById('relayPill');
      relayPill.textContent = relay.connected ? `Relay: ${relay.port}` : 'Relay: Off';
      relayPill.className = 'pill ' + (relay.connected ? 'ok' : 'off');

      const rs485Pill = document.getElementById('rs485Pill');
      rs485Pill.textContent = rs485.connected ? `RS-485: ${rs485.port}` : 'RS-485: Off';
      rs485Pill.className = 'pill ' + (rs485.connected ? 'ok' : 'off');

      // Power Banner
      const banner = document.getElementById('powerBanner');
      const powerText = document.getElementById('powerText');
      const portTag = document.getElementById('relayPortTag');
      portTag.textContent = relay.connected ? relay.port : 'No Port';

      if (!relay.connected) {
        banner.className = 'power-banner';
        powerText.textContent = 'DISCONNECTED';
      } else if (relay.power === true) {
        banner.className = 'power-banner on';
        powerText.textContent = 'POWER ON';
      } else {
        banner.className = 'power-banner off';
        powerText.textContent = 'POWER OFF';
      }

      document.getElementById('btnToggle').disabled = !relay.connected;
      document.getElementById('btnOn').disabled = !relay.connected;
      document.getElementById('btnOff').disabled = !relay.connected;

      const relayConnBadge = document.getElementById('relayConnBadge');
      relayConnBadge.textContent = relay.connected
        ? `${relay.port} @ ${relay.baudrate}`
        : 'Disconnected';
      relayConnBadge.className = 'pill ' + (relay.connected ? 'ok' : 'off');

      const rs485ConnBadge = document.getElementById('rs485ConnBadge');
      rs485ConnBadge.textContent = rs485.connected
        ? `${rs485.port} @ ${rs485.baudrate}`
        : 'Disconnected';
      rs485ConnBadge.className = 'pill ' + (rs485.connected ? 'ok' : 'off');

      syncConnectButtons();

      if (Array.isArray(data.logs)) {
        const box = document.getElementById('logBox');
        box.textContent = data.logs.join('\n') + (data.logs.length ? '\n' : '');
        box.scrollTop = box.scrollHeight;
      }
    }

    function syncConnectButtons() {
      syncOneButton('relay', 'relayPortSelect', 'relayBaudSelect', 'btnConnRelay');
      syncOneButton('rs485', 'rs485PortSelect', 'rs485BaudSelect', 'btnConnRs485');
    }

    function syncOneButton(key, portSelId, baudSelId, btnId) {
      const info = stateSnapshot && stateSnapshot[key];
      const btn = document.getElementById(btnId);
      const chosenPort = document.getElementById(portSelId).value;
      const chosenBaud = parseInt(document.getElementById(baudSelId).value, 10);

      if (info && info.connected) {
        const changed = (chosenPort && chosenPort !== info.port) || (chosenBaud !== info.baudrate);
        if (changed) {
          btn.textContent = 'Switch';
          btn.className = 'btn-ping btn-sm';
        } else {
          btn.textContent = 'Disconnect';
          btn.className = 'btn-off btn-sm';
        }
      } else {
        btn.textContent = 'Connect';
        btn.className = 'btn-ping btn-sm';
      }
    }

    async function refreshStatus() {
      try {
        const r = await fetch('/api/status');
        const data = await r.json();
        applyStatus(data);
      } catch (e) {
        // Silent during background poll
      }
    }

    async function refreshPorts() {
      showErr('connErr', '');
      try {
        const r = await fetch('/api/ports');
        const data = await r.json();
        populateSelect('relayPortSelect', data.relay_ports || [], data.relay_current || '', '-- Select Arduino Port --');
        populateSelect('rs485PortSelect', data.rs485_ports || [], data.rs485_current || '', '-- Select RS-485 Port --');
        if (data.relay_baud) document.getElementById('relayBaudSelect').value = String(data.relay_baud);
        if (data.rs485_baud) document.getElementById('rs485BaudSelect').value = String(data.rs485_baud);
        syncConnectButtons();
      } catch (e) {
        showErr('connErr', 'Failed to load ports: ' + e);
      }
    }

    function populateSelect(id, ports, currentVal, placeholder) {
      const sel = document.getElementById(id);
      const prev = sel.value;
      sel.innerHTML = '';

      const ph = document.createElement('option');
      ph.value = '';
      ph.textContent = placeholder;
      sel.appendChild(ph);

      for (const p of ports) {
        const opt = document.createElement('option');
        opt.value = p.device;
        opt.textContent = `${p.device} - ${p.description}`;
        sel.appendChild(opt);
      }
      if (currentVal) sel.value = currentVal;
      else if (prev && Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
    }

    async function handleDeviceConnect(target) {
      showErr('connErr', '');
      const isRelay = target === 'relay';
      const info = stateSnapshot && stateSnapshot[target];
      const portSel = document.getElementById(isRelay ? 'relayPortSelect' : 'rs485PortSelect');
      const baudSel = document.getElementById(isRelay ? 'relayBaudSelect' : 'rs485BaudSelect');
      const chosenPort = portSel.value;
      const chosenBaud = parseInt(baudSel.value, 10);

      const isSameActive = info && info.connected && chosenPort === info.port && chosenBaud === info.baudrate;
      if (!isSameActive && !chosenPort) {
        showErr('connErr', `Please select a serial port for ${isRelay ? 'Arduino Relay' : 'USB-RS485'} first.`);
        return;
      }

      const payload = {};
      if (isRelay) {
        payload.relay_port = isSameActive ? '' : chosenPort;
        payload.relay_baud = chosenBaud;
      } else {
        payload.rs485_port = isSameActive ? '' : chosenPort;
        payload.rs485_baud = chosenBaud;
      }

      const btn = document.getElementById(isRelay ? 'btnConnRelay' : 'btnConnRs485');
      btn.disabled = true;
      try {
        const r = await fetch('/api/connect', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const data = await r.json();
        if (!r.ok || data.ok === false) {
          showErr('connErr', data.error || 'Connection failed');
        }
        await refreshPorts();
        await refreshStatus();
      } catch (e) {
        showErr('connErr', 'Connection request failed: ' + e);
      } finally {
        btn.disabled = false;
      }
    }

    async function sendPower(action) {
      showErr('powerErr', '');
      const btns = ['btnToggle', 'btnOn', 'btnOff'].map(id => document.getElementById(id));
      btns.forEach(b => b.disabled = true);
      try {
        const r = await fetch('/api/power', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ state: action }),
        });
        const data = await r.json();
        if (!r.ok || !data.ok) {
          showErr('powerErr', data.error || 'Relay command failed');
        }
        await refreshStatus();
      } catch (e) {
        showErr('powerErr', 'Network error: ' + e);
      } finally {
        await refreshStatus();
      }
    }

    function parseIdRange(str) {
      const ids = new Set();
      const parts = str.replace(/[\s]+/g, ',').split(',');
      for (const raw of parts) {
        const p = raw.trim();
        if (!p) continue;
        if (p.includes('-')) {
          const seg = p.split('-');
          if (seg.length === 2 && /^\d+$/.test(seg[0]) && /^\d+$/.test(seg[1])) {
            const s = parseInt(seg[0], 10), e = parseInt(seg[1], 10);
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
      document.getElementById('resultsList').innerHTML = '';
      document.getElementById('statTotal').textContent = '0';
      document.getElementById('statPass').textContent = '0';
      document.getElementById('statFail').textContent = '0';
      showErr('pingErr', '');
    }

    function stopPing() {
      stopRequested = true;
    }

    async function startPing() {
      showErr('pingErr', '');
      const ids = parseIdRange(document.getElementById('rangeInput').value);
      if (ids.length === 0) {
        showErr('pingErr', 'Enter a valid board ID or range, e.g. 1 or 1-10');
        return;
      }
      if (!stateSnapshot || !stateSnapshot.rs485 || !stateSnapshot.rs485.connected) {
        showErr('pingErr', 'RS-485 adapter is not connected. Open USB Port Connections below.');
        document.getElementById('connDetails').open = true;
        return;
      }

      const timeout = parseInt(document.getElementById('timeoutInput').value, 10) || 500;
      const retries = parseInt(document.getElementById('retriesInput').value, 10) || 2;

      clearResults();
      stopRequested = false;
      isPinging = true;
      document.getElementById('btnPing').disabled = true;
      document.getElementById('btnStop').disabled = false;
      document.getElementById('statTotal').textContent = String(ids.length);

      let passCount = 0;
      let failCount = 0;
      const listEl = document.getElementById('resultsList');

      for (const id of ids) {
        if (stopRequested) break;
        try {
          const r = await fetch(`/api/ping?id=${id}&timeout=${timeout}&retries=${retries}`);
          const d = await r.json();
          if (!r.ok && d.error && !('ok' in d)) {
            showErr('pingErr', d.error);
            break;
          }
          if (d.ok) passCount++;
          else failCount++;

          document.getElementById('statPass').textContent = String(passCount);
          document.getElementById('statFail').textContent = String(failCount);

          const item = document.createElement('div');
          item.className = 'res-item';
          const badgeCls = d.ok ? 'badge-pass' : 'badge-fail';
          const badgeTxt = d.ok ? 'PASS' : 'FAIL';
          const detail = d.ok
            ? `v${d.version || '?'} &bull; ${d.latency_ms} ms &bull; ${d.attempts} try`
            : `${d.error || d.raw || 'Timeout'} &bull; ${d.attempts} try`;

          item.innerHTML = `
            <div class="res-left">
              <div class="res-title">Board #${d.id}</div>
              <div class="res-sub">${detail}</div>
            </div>
            <span class="badge ${badgeCls}">${badgeTxt}</span>
          `;
          listEl.appendChild(item);
        } catch (e) {
          failCount++;
          document.getElementById('statFail').textContent = String(failCount);
          appendClientLog(`Ping ${id} error: ${e}`);
        }
      }

      isPinging = false;
      document.getElementById('btnPing').disabled = false;
      document.getElementById('btnStop').disabled = true;
      await refreshStatus();
    }

    (async function init() {
      await refreshPorts();
      await refreshStatus();
      if (stateSnapshot && stateSnapshot.relay.connected && stateSnapshot.rs485.connected) {
        document.getElementById('connDetails').open = false;
      }
      setInterval(() => {
        if (!isPinging) refreshStatus();
      }, 3000);
    })();
  </script>
</body>
</html>
"""


class WebControlApp:
    """Shared thread-safe backend state for RS-485 ping and Arduino relay control."""

    def __init__(self, rs485_baud: int = 9600, relay_baud: int = 115200):
        self.logs: deque = deque(maxlen=150)
        self.logs_lock = threading.Lock()
        self.bus_lock = threading.Lock()
        self.mdns_url: str = ""

        self.bus = RS485BusController(
            baudrate=rs485_baud,
            log_callback=lambda msg, lvl="INFO": self.add_log("RS485", msg, lvl),
        )
        self.relay = RelayController(
            baudrate=relay_baud,
            log_callback=lambda msg, lvl="INFO": self.add_log("RELAY", msg, lvl),
        )

    def add_log(self, source: str, message: str, level: str = "INFO") -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] [{source}/{level}] {message}"
        with self.logs_lock:
            self.logs.append(line)
        print(line, flush=True)

    def get_ports_payload(self) -> Dict[str, Any]:
        rs485_ports = [
            {"device": dev, "description": desc}
            for dev, desc in RS485BusController.get_available_ports()
        ]
        relay_ports = [
            {"device": dev, "description": desc}
            for dev, desc in RelayController.get_available_ports()
        ]
        with self.bus_lock:
            rs485_cur = self.bus.port if self.bus.is_connected() else ""
            rs485_baud = self.bus.baudrate
        relay_cur = self.relay.port if self.relay.is_connected() else ""
        return {
            "rs485_ports": rs485_ports,
            "relay_ports": relay_ports,
            "rs485_current": rs485_cur,
            "relay_current": relay_cur,
            "rs485_baud": rs485_baud,
            "relay_baud": self.relay.baudrate,
        }

    def get_status_payload(self) -> Dict[str, Any]:
        with self.bus_lock:
            rs485_connected = self.bus.is_connected()
            rs485_port = self.bus.port if rs485_connected else ""
            rs485_baud = self.bus.baudrate

        relay_connected = self.relay.is_connected()
        relay_port = self.relay.port if relay_connected else ""
        with self.logs_lock:
            log_lines = list(self.logs)

        return {
            "rs485": {
                "connected": rs485_connected,
                "port": rs485_port,
                "baudrate": rs485_baud,
            },
            "relay": {
                "connected": relay_connected,
                "port": relay_port,
                "baudrate": self.relay.baudrate,
                "power": self.relay.power_on if relay_connected else None,
                "error": self.relay.last_error,
            },
            "mdns_url": self.mdns_url,
            "logs": log_lines,
        }

    def connect_devices(
        self,
        rs485_port: Optional[str] = None,
        relay_port: Optional[str] = None,
        rs485_baud: Optional[int] = None,
        relay_baud: Optional[int] = None,
    ) -> Tuple[bool, str]:
        errors: List[str] = []

        # Prevent assigning the exact same physical COM port to both devices
        with self.bus_lock:
            active_rs485 = self.bus.port if self.bus.is_connected() else ""
        active_relay = self.relay.port if self.relay.is_connected() else ""

        target_rs485 = active_rs485 if rs485_port is None else rs485_port
        target_relay = active_relay if relay_port is None else relay_port
        if (
            target_rs485
            and target_relay
            and target_rs485 == target_relay
            and not target_rs485.startswith("DEMO_SIMULATOR")
        ):
            return (
                False,
                f"RS-485 and Arduino Relay cannot use the same serial port ({target_rs485}).",
            )

        if rs485_port is not None:
            with self.bus_lock:
                if rs485_port == "":
                    self.bus.disconnect()
                    self.bus.port = ""
                else:
                    if not self.bus.connect(port=rs485_port, baudrate=rs485_baud):
                        errors.append(f"RS-485 failed to open {rs485_port}")

        if relay_port is not None:
            if relay_port == "":
                self.relay.disconnect()
            else:
                if not self.relay.connect(port=relay_port, baudrate=relay_baud):
                    errors.append(self.relay.last_error or f"Relay failed to open {relay_port}")

        if errors:
            return False, "; ".join(errors)
        return True, ""

    def control_power(self, action: str) -> Tuple[int, Dict[str, Any]]:
        norm = action.strip().lower()
        if norm not in ("on", "off", "toggle", "1", "0", "true", "false"):
            return HTTPStatus.BAD_REQUEST, {
                "ok": False,
                "error": "Invalid state. Use 'on', 'off', or 'toggle'.",
            }

        if not self.relay.is_connected():
            return HTTPStatus.CONFLICT, {
                "ok": False,
                "error": "Arduino relay is not connected.",
            }

        if norm == "toggle":
            ok, state, raw = self.relay.toggle_power()
        elif norm in ("on", "1", "true"):
            ok, state, raw = self.relay.set_power(True)
        else:
            ok, state, raw = self.relay.set_power(False)

        if not ok:
            return HTTPStatus.BAD_GATEWAY, {
                "ok": False,
                "power": state,
                "error": raw,
            }

        return HTTPStatus.OK, {
            "ok": True,
            "power": state,
            "raw": raw,
        }

    def ping_board(
        self,
        board_id: int,
        timeout_ms: int = 500,
        retries: int = 2,
    ) -> Tuple[int, Dict[str, Any]]:
        if board_id < 0 or board_id > 4095:
            return HTTPStatus.BAD_REQUEST, {"error": "board id must be between 0 and 4095"}

        timeout_s = max(0.05, min(5.0, timeout_ms / 1000.0))
        retries = max(1, min(5, retries))

        with self.bus_lock:
            if not self.bus.is_connected():
                return HTTPStatus.CONFLICT, {"error": "RS-485 adapter is not connected"}
            res = self.bus.ping_board(
                board_id=board_id,
                retries=retries,
                timeout=timeout_s,
            )

        return HTTPStatus.OK, {
            "id": res.board_id,
            "ok": res.success,
            "version": res.version or "",
            "latency_ms": round(res.response_time_ms),
            "attempts": res.attempts,
            "raw": res.raw_response,
            "error": res.error_msg,
        }

    def close(self) -> None:
        with self.bus_lock:
            self.bus.disconnect()
        self.relay.disconnect()


def make_handler(app: WebControlApp):
    """Create a request handler class bound to a WebControlApp instance."""

    class DispenserWebHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Keep terminal focused on serial/relay events instead of noisy HTTP logs
            pass

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        @staticmethod
        def _parse_optional_baud(val: Any) -> Optional[int]:
            if val is None or val == "":
                return None
            try:
                baud = int(val)
                return baud if baud > 0 else None
            except (TypeError, ValueError):
                return None

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path == "/":
                self._send_html(INDEX_HTML)
            elif parsed.path == "/api/status":
                self._send_json(HTTPStatus.OK, app.get_status_payload())
            elif parsed.path == "/api/ports":
                self._send_json(HTTPStatus.OK, app.get_ports_payload())
            elif parsed.path == "/api/ping":
                self._handle_ping(qs)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path == "/api/power":
                try:
                    body = self._read_json_body()
                except Exception:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON"})
                    return
                state = body.get("state") if "state" in body else (qs.get("state", [""])[0])
                status, payload = app.control_power(str(state or ""))
                self._send_json(status, payload)
            elif parsed.path == "/api/connect":
                try:
                    body = self._read_json_body()
                except Exception:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON"})
                    return
                rs485_port = body.get("rs485_port") if "rs485_port" in body else None
                relay_port = body.get("relay_port") if "relay_port" in body else None
                rs485_baud = self._parse_optional_baud(body.get("rs485_baud"))
                relay_baud = self._parse_optional_baud(body.get("relay_baud"))
                ok, err = app.connect_devices(
                    rs485_port=rs485_port,
                    relay_port=relay_port,
                    rs485_baud=rs485_baud,
                    relay_baud=relay_baud,
                )
                status = HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST
                self._send_json(status, {"ok": ok, "error": err})
            elif parsed.path == "/api/ping":
                self._handle_ping(qs)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def _handle_ping(self, qs: Dict[str, List[str]]) -> None:
            raw_id = qs.get("id", [""])[0]
            try:
                board_id = int(raw_id)
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing or invalid integer id"})
                return

            try:
                timeout_ms = int(qs.get("timeout", ["500"])[0])
            except ValueError:
                timeout_ms = 500
            try:
                retries = int(qs.get("retries", ["2"])[0])
            except ValueError:
                retries = 2

            status, payload = app.ping_board(board_id, timeout_ms=timeout_ms, retries=retries)
            self._send_json(status, payload)

    return DispenserWebHandler


def get_primary_lan_ip() -> Optional[str]:
    """Return the primary default-route IPv4 address if available."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            primary = sock.getsockname()[0]
        finally:
            sock.close()
        if primary and not primary.startswith("127."):
            return primary
    except Exception:
        pass
    return None


def get_local_lan_ips() -> List[str]:
    """Return non-loopback IPv4 addresses for printing mobile access URLs."""
    ips: List[str] = []
    primary = get_primary_lan_ip()
    if primary:
        ips.append(primary)

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass

    return ips


def create_server(
    app: WebControlApp,
    host: str = "0.0.0.0",
    http_port: int = 8080,
) -> ThreadingHTTPServer:
    """Instantiate a ThreadingHTTPServer bound to the given host/port."""
    handler_cls = make_handler(app)
    return ThreadingHTTPServer((host, http_port), handler_cls)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Mobile Web Server for RS-485 Dispenser Ping & Arduino Pin A5 Power Relay"
    )
    parser.add_argument("--rs485-port", default="", help="RS-485 COM port (e.g. COM3 or DEMO_SIMULATOR)")
    parser.add_argument("--relay-port", default="", help="Arduino Relay COM port (e.g. COM4 or DEMO_SIMULATOR)")
    parser.add_argument("--rs485-baud", type=int, default=9600, help="RS-485 baudrate (default: 9600)")
    parser.add_argument("--relay-baud", type=int, default=115200, help="Arduino Relay baudrate (default: 115200)")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0 for LAN/mobile access)")
    parser.add_argument("--http-port", type=int, default=8080, help="HTTP port (default: 8080)")
    parser.add_argument(
        "--mdns-name",
        default="dispenser",
        help="mDNS hostname for fixed .local URL (default: dispenser -> dispenser.local)",
    )
    parser.add_argument("--no-mdns", action="store_true", help="Disable mDNS (.local) responder")
    parser.add_argument("--demo", action="store_true", help="Connect both RS-485 and Relay to DEMO_SIMULATOR")
    args = parser.parse_args()

    mdns_hostname = ""
    if not args.no_mdns:
        try:
            mdns_hostname = normalize_mdns_hostname(args.mdns_name)
        except ValueError as exc:
            parser.error(str(exc))

    app = WebControlApp(rs485_baud=args.rs485_baud, relay_baud=args.relay_baud)

    rs485_port = "DEMO_SIMULATOR" if args.demo else (args.rs485_port or None)
    relay_port = "DEMO_SIMULATOR" if args.demo else (args.relay_port or None)
    if rs485_port or relay_port:
        ok, err = app.connect_devices(rs485_port=rs485_port, relay_port=relay_port)
        if not ok:
            print(f"[WARN] Startup connection issue: {err}")

    server = create_server(app, host=args.host, http_port=args.http_port)

    primary_ip = get_primary_lan_ip()
    lan_ips = get_local_lan_ips()
    mdns: Optional[MDNSAdvertiser] = None
    mdns_status_msg = "Disabled (--no-mdns)"
    if not args.no_mdns:
        mdns_ips = select_mdns_ipv4_addresses(args.host, lan_ips, primary_ip=primary_ip)
        mdns = MDNSAdvertiser(
            hostname=mdns_hostname,
            port=args.http_port,
            addresses=mdns_ips,
            log_callback=lambda msg, lvl="INFO": app.add_log("MDNS", msg, lvl),
        )
        ok_mdns, detail = mdns.start()
        if ok_mdns:
            app.mdns_url = mdns.url
            mdns_status_msg = f"{mdns.url}  (via {detail})"
        else:
            mdns_status_msg = f"Unavailable ({detail})"

    print("=" * 64)
    print(" Dispenser Mobile Web Control Server")
    print("=" * 64)
    print(f" Fixed URL    : {mdns_status_msg}")
    print(f" Local PC URL : http://127.0.0.1:{args.http_port}")
    for ip in lan_ips:
        print(f" Mobile URL   : http://{ip}:{args.http_port}")
    if app.mdns_url:
        print(f" Tip: Open {app.mdns_url} on your phone or PC (same Wi-Fi).")
    else:
        print(" Tip: Connect your phone to the same Wi-Fi and open a Mobile URL.")
    print(" Press Ctrl+C to stop.")
    print("=" * 64)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down web server...")
    finally:
        if mdns is not None:
            mdns.stop()
        server.server_close()
        app.close()


if __name__ == "__main__":
    main()
