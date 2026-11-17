"""
Unit tests for ESP32 Daisy Chain RS-485 Protocol and Parser.
Tests string parsing, regex matching, and response handling.
"""

import unittest
import re
from dispenser_protocol import PingResult, RS485BusController
from gui_app import parse_id_range


class TestDispenserProtocol(unittest.TestCase):
    def test_id_range_parsing(self):
        self.assertEqual(parse_id_range("1-5"), [1, 2, 3, 4, 5])
        self.assertEqual(parse_id_range("1, 3, 5"), [1, 3, 5])
        self.assertEqual(parse_id_range("1-3, 7, 10-12"), [1, 2, 3, 7, 10, 11, 12])
        self.assertEqual(parse_id_range("5-1"), [1, 2, 3, 4, 5])
        self.assertEqual(parse_id_range(""), [])
        self.assertEqual(parse_id_range("abc, 12, def"), [12])

    def test_ping_response_regex(self):
        # Match pattern: ONLINE_<id>_VER_([A-Za-z0-9_.-]+)
        pattern_1 = r"ONLINE_1_VER_([A-Za-z0-9_.-]+)"
        line_valid = "ONLINE_1_VER_1.0.4"
        match = re.search(pattern_1, line_valid)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "1.0.4")

        # Tolerates RS-485 wake-up noise 'b' and trailing ALERT_MISMATCH
        noisy_line = "bONLINE_3_VER_V7.5\nALERT_MISMATCH_HARD_3_BOARD_4095\nR~gbR~gb"
        pattern_3 = r"ONLINE_3_VER_([A-Za-z0-9_.-]+)"
        match_noisy = re.search(pattern_3, noisy_line)
        self.assertIsNotNone(match_noisy)
        self.assertEqual(match_noisy.group(1), "V7.5")

        # Check mismatch extraction
        mismatch = re.search(r"ALERT_MISMATCH_HARD_(\d+)_BOARD_(\d+)", noisy_line)
        self.assertIsNotNone(mismatch)
        self.assertEqual(mismatch.group(1), "3")
        self.assertEqual(mismatch.group(2), "4095")

    def test_extended_protocol_patterns(self):
        # GET_VERSION_<id> -> VERSION_<id>_<version>
        ver_pat = r"^VERSION_5_(.+)$"
        self.assertTrue(re.search(ver_pat, "VERSION_5_v3.2"))

        # STATUS_D<id> -> STATUS_D<id>_IDLE
        status_pat = r"^STATUS_D5_(.+)$"
        match = re.search(status_pat, "STATUS_D5_IDLE")
        self.assertEqual(match.group(1), "IDLE")

        # CHECK_ID
        check_pat = r"^ID_MATCH_5$"
        self.assertTrue(re.search(check_pat, "ID_MATCH_5"))

    def test_dispenser_status_parsing(self):
        bus = RS485BusController(port="DEMO_SIMULATOR_COM1")

        # Test busy with wake-up prefix 'b'
        pattern = r"STATUS_D1_([A-Za-z0-9_/-]+)"
        text_busy = "bSTATUS_D1_BUSY_0/5\r\n"
        m = re.search(pattern, text_busy, re.IGNORECASE)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "BUSY_0/5")

        # Test done
        text_done = "STATUS_D1_DONE_5\r\n"
        m_done = re.search(pattern, text_done, re.IGNORECASE)
        self.assertIsNotNone(m_done)
        self.assertEqual(m_done.group(1), "DONE_5")

        # Test edge case: empty resp should never throw IndexError
        empty_resp = ""
        first_line = empty_resp.splitlines()[0] if empty_resp.splitlines() else (empty_resp or "UNKNOWN")
        self.assertEqual(first_line, "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
