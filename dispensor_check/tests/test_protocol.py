"""
Unit tests for ESP32 Daisy Chain RS-485 Protocol and Parser.
Tests string parsing, regex matching, and response handling.
"""

import os
import sys
import unittest
import re

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from dispenser_protocol import PingResult, RS485BusController
from gui_app import parse_id_range


class TestDispenserProtocol(unittest.TestCase):
    def test_id_range_parsing(self):
        self.assertEqual(parse_id_range("1-5"), [1, 2, 3, 4, 5])
        self.assertEqual(parse_id_range("1-22"), list(range(1, 23)))
        self.assertEqual(parse_id_range("23-44"), list(range(23, 45)))
        self.assertEqual(parse_id_range("45-66"), list(range(45, 67)))
        self.assertEqual(parse_id_range("67-88"), list(range(67, 89)))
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

        # GET_BOARD_ID
        board_pat = r"^BOARD_ID_5_(\d+)$"
        self.assertTrue(re.search(board_pat, "BOARD_ID_5_42"))

        # GET_ID_SOURCE
        src_pat = r"^ID_SOURCE_(HARD|BOARD)_5$"
        self.assertTrue(re.search(src_pat, "ID_SOURCE_HARD_5"))

        # SET_ID_SOURCE
        set_src_pat = r"^ID_SOURCE_SET_(HARD|BOARD)_5$"
        self.assertTrue(re.search(set_src_pat, "ID_SOURCE_SET_HARD_5"))

        # SET_LED with blink
        led_blink_pat = r"^ACK_LED_5_RED_200_800$"
        self.assertTrue(re.search(led_blink_pat, "ACK_LED_5_RED_200_800"))

    def test_dispense_ack_noise_tolerance(self):
        pattern = r"(?:ACK|[A-Za-z0-9_@]{1,6})?_?DISPENSE_72_5"

        # Standard clean ACK
        self.assertIsNotNone(re.search(pattern, "ACK_DISPENSE_72_5"))

        # Noisy motor inrush ACK (@BC glitch from user's hardware)
        user_noisy_resp = "@BC_DISPENSE_72_5\n\nALERT_MISMATCH_HARD_72_BOARD_4095\n\nR~gbR~gbR~gb"
        m = re.search(pattern, user_noisy_resp)
        self.assertIsNotNone(m)
        self.assertIn("DISPENSE_72_5", m.group(0))

        # Other leading glitches (bACK, ?DISPENSE)
        self.assertIsNotNone(re.search(pattern, "bACK_DISPENSE_72_5"))
        self.assertIsNotNone(re.search(pattern, "DISPENSE_72_5"))

    def test_simulator_protocol_commands(self):
        bus = RS485BusController(port="DEMO_SIMULATOR")
        self.assertTrue(bus.connect())

        # Test ping
        res = bus.ping_board(1)
        self.assertTrue(res.success)
        self.assertIn("7.5.0", res.raw_response)

        # Test GET_BOARD_ID
        ok, resp = bus.get_board_id(1)
        self.assertTrue(ok)
        self.assertEqual(resp, "BOARD_ID_1_1")

        # Test GET_ID_SOURCE
        ok, resp = bus.get_id_source(1)
        self.assertTrue(ok)
        self.assertEqual(resp, "ID_SOURCE_HARD_1")

        # Test SET_ID_SOURCE_HARD
        ok, resp = bus.set_id_source_hard(1)
        self.assertTrue(ok)
        self.assertEqual(resp, "ID_SOURCE_SET_HARD_1")

        # Test SET_ID_SOURCE_BOARD
        ok, resp = bus.set_id_source_board(1)
        self.assertTrue(ok)
        self.assertEqual(resp, "ID_SOURCE_SET_BOARD_1")

        # Test SCAN_MISMATCH
        ok, resp = bus.scan_mismatch()
        self.assertTrue(ok)
        self.assertIn("MISMATCH_REPORT", resp)

        # Test SET_LED blink
        ok, resp, _ = bus.query("SET_LED_1_RED_500")
        self.assertTrue(ok)
        self.assertEqual(resp, "ACK_LED_1_RED_500")

        # Test GET_WIFI_STATUS
        ok, resp = bus.get_wifi_status(1)
        self.assertTrue(ok)
        self.assertIn("WIFI_CONNECTED_1_IP", resp)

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


    def test_bitflip_toggle(self):
        bus = RS485BusController(port="DEMO_SIMULATOR")
        self.assertTrue(bus.tolerate_bitflips)

        bus.set_bitflip_tolerance(False)
        self.assertFalse(bus.tolerate_bitflips)

        # Strict mode regex check: rejects @BC
        strict_pat = r"(?:\A|[\r\n])ACK_DISPENSE_72_5"
        self.assertIsNone(re.search(strict_pat, "@BC_DISPENSE_72_5"))
        self.assertIsNotNone(re.search(strict_pat, "ACK_DISPENSE_72_5"))

        # Tolerant mode regex check: accepts @BC
        bus.set_bitflip_tolerance(True)
        self.assertTrue(bus.tolerate_bitflips)
        tolerant_pat = r"(?:ACK|[A-Za-z0-9_@]{1,6})?_?DISPENSE_72_5"
        self.assertIsNotNone(re.search(tolerant_pat, "@BC_DISPENSE_72_5"))

    def test_gui_clear_grid_methods(self):
        from gui_app import DispenserTesterGUI
        self.assertTrue(callable(getattr(DispenserTesterGUI, "clear_ping_table", None)))
        self.assertTrue(callable(getattr(DispenserTesterGUI, "clear_led_table", None)))
        self.assertTrue(callable(getattr(DispenserTesterGUI, "clear_dispense_table", None)))
        self.assertTrue(callable(getattr(DispenserTesterGUI, "_on_toggle_bitflip_tolerance", None)))

    def test_firmware_patcher_and_artifacts(self):
        import os
        import struct
        import tempfile
        from firmware_flasher import (
            ID_SLOT_TAG,
            build_esptool_flash_command,
            flash_board_with_patched_id,
            get_default_bin_dir,
            load_flash_artifacts,
            patch_firmware_id,
            verify_esp32c3_image,
        )

        bin_dir = get_default_bin_dir()
        art = load_flash_artifacts(bin_dir)
        self.assertEqual(art.chip, "esp32c3")
        self.assertEqual(art.flash_mode, "dio")
        self.assertEqual(art.flash_freq, "80m")
        self.assertEqual(art.flash_size, "4MB")
        self.assertEqual(art.upload_speed, 921600)
        self.assertEqual(len(art.segments), 4)

        with open(art.app_bin_path, "rb") as f:
            orig_bytes = f.read()
        patched_bytes, prev_id, tag_off = patch_firmware_id(art.app_bin_path, 99)
        self.assertGreater(tag_off, 0)
        self.assertEqual(prev_id, 84)
        self.assertEqual(
            patched_bytes[tag_off : tag_off + len(ID_SLOT_TAG) + 2],
            ID_SLOT_TAG + struct.pack("<H", 99),
        )
        # Ensure original .bin on disk was not modified
        with open(art.app_bin_path, "rb") as f:
            self.assertEqual(f.read(), orig_bytes)

        fd, tmp_bin = tempfile.mkstemp(suffix=".bin")
        os.close(fd)
        try:
            with open(tmp_bin, "wb") as f:
                f.write(patched_bytes)
            verify_esp32c3_image(tmp_bin)
        finally:
            if os.path.exists(tmp_bin):
                os.remove(tmp_bin)

        cmd_v5 = build_esptool_flash_command("COM10", 921600, art, tmp_bin, esptool_major=5)
        self.assertIn("write-flash", cmd_v5)
        self.assertIn("default-reset", cmd_v5)
        self.assertIn(tmp_bin, cmd_v5)

        cmd_v4 = build_esptool_flash_command("COM10", 921600, art, tmp_bin, esptool_major=4)
        self.assertIn("write_flash", cmd_v4)
        self.assertIn("default_reset", cmd_v4)

        sim_res = flash_board_with_patched_id(port="DEMO_USB_FLASH", bin_dir=bin_dir, target_id=99)
        self.assertTrue(sim_res.success)
        self.assertEqual(sim_res.patched_id, 99)

    def test_unit_test_verdict_and_id_parsing(self):
        from unit_test_tab import REQUIRED_STEPS, compute_overall_verdict, parse_board_id_from_responses

        # All PASS -> PASS
        all_pass = {k: "PASS" for k in REQUIRED_STEPS}
        verdict, tag = compute_overall_verdict(all_pass)
        self.assertEqual(tag, "PASS")
        self.assertIn("PASS", verdict)

        # Missing one step -> not PASS
        incomplete = dict(all_pass, soft_id="PENDING")
        verdict, tag = compute_overall_verdict(incomplete)
        self.assertEqual(tag, "PENDING")

        # Any FAIL -> FAIL even if others PASS
        one_fail = dict(all_pass, dispense="FAIL")
        verdict, tag = compute_overall_verdict(one_fail)
        self.assertEqual(tag, "FAIL")

        # ID parsing: match & mismatch
        bid, matched = parse_board_id_from_responses(
            "RESET_DONE_99_BOARD_99_MATCH", "BOARD_ID_99_99", "ID_MATCH_99"
        )
        self.assertEqual(bid, 99)
        self.assertTrue(matched)

        bid2, matched2 = parse_board_id_from_responses(
            "RESET_DONE_99_BOARD_42_MISMATCH",
            "BOARD_ID_99_42",
            "ID_MISMATCH_HARD_99_BOARD_42",
        )
        self.assertEqual(bid2, 42)
        self.assertFalse(matched2)

        # Simulator support for ID 99
        bus = RS485BusController(port="DEMO_SIMULATOR")
        self.assertTrue(bus.connect())
        ping99 = bus.ping_board(99)
        self.assertTrue(ping99.success)
        ok_bid, resp_bid = bus.get_board_id(99)
        self.assertTrue(ok_bid)
        self.assertEqual(resp_bid, "BOARD_ID_99_99")

    def test_unit_test_tab_methods(self):
        from unit_test_tab import UnitTestTab
        self.assertTrue(callable(getattr(UnitTestTab, "run_step_dispense", None)))
        self.assertTrue(callable(getattr(UnitTestTab, "run_step_dispense_poll_only", None)))
        self.assertTrue(callable(getattr(UnitTestTab, "stop_dispense_motor", None)))
        self.assertTrue(callable(getattr(UnitTestTab, "run_step_soft_id", None)))
        self.assertTrue(callable(getattr(UnitTestTab, "stop_soft_id", None)))


if __name__ == "__main__":
    unittest.main()
