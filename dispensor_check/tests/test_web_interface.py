"""
Unit & HTTP handler tests for RelayController, WebControlApp, and DispenserWebHandler.
Uses in-memory serial and socket mocks so tests run reliably without hardware or TCP ports.
"""

import io
import json
import os
import socket
import struct
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from mdns_service import (
    DNS_CLASS_IN,
    DNS_TYPE_A,
    MDNSAdvertiser,
    build_mdns_a_response,
    decode_dns_name,
    encode_dns_name,
    format_mdns_url,
    normalize_mdns_hostname,
    parse_mdns_queries,
    select_mdns_ipv4_addresses,
)
from relay_controller import RelayController
from web_server import WebControlApp, make_handler


class FakeArduinoSerial:
    """In-memory mock mimicking arduino_relay_power.ino over pyserial."""

    def __init__(self, *args, **kwargs):
        self.is_open = True
        self.power_on = False
        self._rx_buf = bytearray(b"READY_RELAY_A5\r\n")

    @property
    def in_waiting(self) -> int:
        return len(self._rx_buf)

    def read(self, size: int = 1) -> bytes:
        chunk = bytes(self._rx_buf[:size])
        del self._rx_buf[:size]
        return chunk

    def write(self, data: bytes) -> int:
        text = data.decode("utf-8", errors="ignore")
        for line in text.splitlines():
            cmd = line.strip().upper()
            if not cmd:
                continue
            if cmd == "PING":
                self._rx_buf.extend(b"PONG_RELAY\r\n")
            elif cmd == "POWER_ON":
                self.power_on = True
                self._rx_buf.extend(b"POWER_STATE_ON\r\n")
            elif cmd == "POWER_OFF":
                self.power_on = False
                self._rx_buf.extend(b"POWER_STATE_OFF\r\n")
            elif cmd == "POWER_TOGGLE":
                self.power_on = not self.power_on
                reply = b"POWER_STATE_ON\r\n" if self.power_on else b"POWER_STATE_OFF\r\n"
                self._rx_buf.extend(reply)
            elif cmd == "STATUS":
                reply = b"POWER_STATE_ON\r\n" if self.power_on else b"POWER_STATE_OFF\r\n"
                self._rx_buf.extend(reply)
            else:
                self._rx_buf.extend(f"ERR_UNKNOWN_CMD:{cmd}\r\n".encode("utf-8"))
        return len(data)

    def reset_input_buffer(self) -> None:
        self._rx_buf.clear()

    def close(self) -> None:
        self.is_open = False


class FakeHTTPSocket:
    """In-memory socket adapter for driving BaseHTTPRequestHandler directly."""

    def __init__(self, raw_request: bytes):
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass

    @property
    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


class TestRelayController(unittest.TestCase):
    def test_demo_simulator_lifecycle(self):
        relay = RelayController()
        self.assertFalse(relay.is_connected())
        self.assertTrue(relay.connect("DEMO_SIMULATOR"))
        self.assertTrue(relay.is_connected())
        self.assertIs(relay.power_on, False)

        ok, state, raw = relay.set_power(True)
        self.assertTrue(ok)
        self.assertIs(state, True)
        self.assertEqual(raw, "POWER_STATE_ON")

        ok, state, raw = relay.toggle_power()
        self.assertTrue(ok)
        self.assertIs(state, False)
        self.assertEqual(raw, "POWER_STATE_OFF")

        ok, state, raw = relay.get_status()
        self.assertTrue(ok)
        self.assertIs(state, False)

        relay.disconnect()
        self.assertFalse(relay.is_connected())

    def test_mock_arduino_serial_protocol(self):
        with patch("relay_controller.serial.Serial", side_effect=FakeArduinoSerial):
            relay = RelayController()
            self.assertTrue(relay.connect("COM99", handshake_timeout=1.0))
            self.assertIs(relay.power_on, False)

            ok, state, _ = relay.set_power(True)
            self.assertTrue(ok)
            self.assertIs(state, True)

            ok, state, _ = relay.toggle_power()
            self.assertTrue(ok)
            self.assertIs(state, False)

            ok, state, _ = relay.set_power(False)
            self.assertTrue(ok)
            self.assertIs(state, False)

            relay.disconnect()
            self.assertFalse(relay.is_connected())


class TestWebServerAPI(unittest.TestCase):
    def setUp(self):
        self.app = WebControlApp()
        self.handler_cls = make_handler(self.app)

    def tearDown(self):
        self.app.close()

    def _request(self, path: str, method: str = "GET", json_body=None):
        body_bytes = b""
        headers = "Host: localhost\r\n"
        if json_body is not None:
            body_bytes = json.dumps(json_body).encode("utf-8")
            headers += (
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(body_bytes)}\r\n"
            )
        raw_req = f"{method} {path} HTTP/1.1\r\n{headers}\r\n".encode("utf-8") + body_bytes
        sock = FakeHTTPSocket(raw_req)
        self.handler_cls(sock, ("127.0.0.1", 50000), None)
        raw_resp = sock.raw_response
        head, _, payload = raw_resp.partition(b"\r\n\r\n")
        status_line = head.splitlines()[0].decode("utf-8")
        status_code = int(status_line.split(" ")[1])
        return status_code, payload.decode("utf-8")

    def test_html_index_serves_mobile_ui(self):
        status, body = self._request("/")
        self.assertEqual(status, 200)
        self.assertIn("viewport", body)
        self.assertIn("Toggle Power ON / OFF", body)
        self.assertIn("/api/ping", body)

    def test_ports_connect_power_and_ping_flow(self):
        # Initially disconnected: power and ping return 409 Conflict
        status, body = self._request("/api/power", method="POST", json_body={"state": "toggle"})
        self.assertEqual(status, 409)
        self.assertFalse(json.loads(body)["ok"])

        status, _ = self._request("/api/ping?id=1")
        self.assertEqual(status, 409)

        # List ports includes DEMO_SIMULATOR
        status, body = self._request("/api/ports")
        self.assertEqual(status, 200)
        ports_data = json.loads(body)
        self.assertTrue(any(p["device"] == "DEMO_SIMULATOR" for p in ports_data["rs485_ports"]))
        self.assertTrue(any(p["device"] == "DEMO_SIMULATOR" for p in ports_data["relay_ports"]))

        # Connect both in simulator mode with explicit per-device baudrates
        status, body = self._request(
            "/api/connect",
            method="POST",
            json_body={
                "rs485_port": "DEMO_SIMULATOR",
                "relay_port": "DEMO_SIMULATOR",
                "rs485_baud": 9600,
                "relay_baud": 115200,
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

        # Reject assigning the exact same physical COM port to both devices
        status, body = self._request(
            "/api/connect",
            method="POST",
            json_body={"rs485_port": "COM5", "relay_port": "COM5"},
        )
        self.assertEqual(status, 400)
        self.assertIn("same serial port", json.loads(body)["error"])

        # Power ON -> TOGGLE -> OFF
        status, body = self._request("/api/power", method="POST", json_body={"state": "on"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["power"])

        status, body = self._request("/api/power", method="POST", json_body={"state": "toggle"})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["power"])

        # Invalid power state -> 400
        status, _ = self._request("/api/power", method="POST", json_body={"state": "bogus"})
        self.assertEqual(status, 400)

        # Ping board 1 (online in DEMO_SIMULATOR)
        status, body = self._request("/api/ping?id=1&timeout=300&retries=1")
        self.assertEqual(status, 200)
        ping_ok = json.loads(body)
        self.assertTrue(ping_ok["ok"])
        self.assertEqual(ping_ok["id"], 1)
        self.assertIn("7.5.0", ping_ok["version"])

        # Ping board 999 (offline in DEMO_SIMULATOR)
        status, body = self._request("/api/ping?id=999&timeout=100&retries=1")
        self.assertEqual(status, 200)
        ping_fail = json.loads(body)
        self.assertFalse(ping_fail["ok"])

        # Status reflects connected state
        status, body = self._request("/api/status")
        self.assertEqual(status, 200)
        st = json.loads(body)
        self.assertTrue(st["rs485"]["connected"])
        self.assertTrue(st["relay"]["connected"])
        self.assertIs(st["relay"]["power"], False)
        self.assertEqual(st["mdns_url"], "")

        self.app.mdns_url = "http://dispenser.local:8080"
        status, body = self._request("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["mdns_url"], "http://dispenser.local:8080")


class TestMDNSService(unittest.TestCase):
    def test_hostname_and_url_formatting(self):
        self.assertEqual(normalize_mdns_hostname("dispenser"), "dispenser")
        self.assertEqual(normalize_mdns_hostname("Dispenser.LOCAL."), "dispenser")
        self.assertEqual(normalize_mdns_hostname("orange-pi-1.local"), "orange-pi-1")
        self.assertEqual(format_mdns_url("dispenser", 8080), "http://dispenser.local:8080")
        self.assertEqual(format_mdns_url("dispenser.local", 80), "http://dispenser.local")

        for bad in ("", ".local", "-bad", "bad-", "bad_name", "a" * 64):
            with self.assertRaises(ValueError):
                normalize_mdns_hostname(bad)

    def test_select_mdns_ipv4_addresses(self):
        self.assertEqual(
            select_mdns_ipv4_addresses("192.168.1.50", ["192.168.96.1", "192.168.1.2"], primary_ip="192.168.1.2"),
            ["192.168.1.50"],
        )
        self.assertEqual(
            select_mdns_ipv4_addresses("0.0.0.0", ["192.168.96.1", "192.168.1.2"], primary_ip="192.168.1.2"),
            ["192.168.1.2"],
        )
        self.assertEqual(
            select_mdns_ipv4_addresses("0.0.0.0", ["127.0.0.1", "169.254.1.2", "192.168.1.20"], primary_ip=None),
            ["192.168.1.20"],
        )

    def test_dns_wire_query_and_a_response_roundtrip(self):
        qname = encode_dns_name("dispenser.local")
        query_pkt = struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0) + qname + struct.pack("!HH", DNS_TYPE_A, DNS_CLASS_IN | 0x8000)

        tx_id, queries = parse_mdns_queries(query_pkt)
        self.assertEqual(tx_id, 0x1234)
        self.assertEqual(queries, [("dispenser.local", DNS_TYPE_A, DNS_CLASS_IN, True)])

        resp_pkt = build_mdns_a_response("dispenser.local", ["192.168.1.42"], ttl=120, tx_id=tx_id)
        r_tx, r_flags, qd, an, ns, ar = struct.unpack("!HHHHHH", resp_pkt[:12])
        self.assertEqual((r_tx, r_flags, qd, an, ns, ar), (0x1234, 0x8400, 0, 1, 0, 0))
        decoded_name, pos = decode_dns_name(resp_pkt, 12)
        self.assertEqual(decoded_name, "dispenser.local")
        rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", resp_pkt[pos : pos + 10])
        self.assertEqual((rtype, rclass, ttl, rdlen), (DNS_TYPE_A, DNS_CLASS_IN | 0x8000, 120, 4))
        self.assertEqual(socket.inet_ntoa(resp_pkt[pos + 10 : pos + 14]), "192.168.1.42")

    def test_mdns_advertiser_stdlib_fallback_and_zeroconf_mock(self):
        # 1. Mocked zeroconf backend
        fake_zc_instance = MagicMock()
        fake_zc_cls = MagicMock(return_value=fake_zc_instance)
        fake_service_info = MagicMock()
        fake_module = SimpleNamespace(
            IPVersion=SimpleNamespace(V4Only="V4Only"),
            ServiceInfo=fake_service_info,
            Zeroconf=fake_zc_cls,
        )
        with patch.dict(sys.modules, {"zeroconf": fake_module}):
            adv = MDNSAdvertiser("dispenser", 8080, ["192.168.1.2"])
            ok, backend = adv.start()
            self.assertTrue(ok)
            self.assertEqual(backend, "zeroconf")
            self.assertEqual(adv.url, "http://dispenser.local:8080")
            fake_zc_instance.register_service.assert_called_once()
            adv.stop()
            fake_zc_instance.unregister_service.assert_called_once()
            fake_zc_instance.close.assert_called_once()

        # 2. Stdlib fallback when zeroconf is absent
        fake_sock = MagicMock()
        fake_sock.recvfrom.side_effect = socket.timeout()
        with patch.dict(sys.modules, {"zeroconf": None}), patch("mdns_service.socket.socket", return_value=fake_sock):
            adv = MDNSAdvertiser("dispenser", 8080, ["192.168.1.2"])
            ok, backend = adv.start()
            self.assertTrue(ok)
            self.assertEqual(backend, "stdlib")
            fake_sock.bind.assert_called_once_with(("", 5353))
            self.assertGreaterEqual(fake_sock.sendto.call_count, 1)
            adv.stop()
            fake_sock.close.assert_called()

    def test_orangepi_files_match_src(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        for fname in ("web_server.py", "mdns_service.py", "dispenser_protocol.py", "relay_controller.py"):
            with open(os.path.join(root, "src", fname), "rb") as f1, open(
                os.path.join(root, "orangepi_web_server", fname), "rb"
            ) as f2:
                self.assertEqual(f1.read(), f2.read(), f"{fname} differs between src/ and orangepi_web_server/")


if __name__ == "__main__":
    unittest.main()
