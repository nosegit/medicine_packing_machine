"""Unit tests for Modbus-RTU transport and Kamoer stepper motor driver."""

from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path
from typing import Callable, List

# Ensure project root is importable when running unittest from any cwd.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import drive_stepper  # noqa: E402
import gui_app  # noqa: E402
from kamoer_stepper import KamoerStepper, scan_modbus_bus  # noqa: E402
from modbus_rtu import (  # noqa: E402
    ModbusCRCError,
    ModbusExceptionResponse,
    ModbusRTUClient,
    ModbusTimeoutError,
    append_crc,
    modbus_crc16,
    verify_crc,
)


class FakeSerial:
    """In-memory serial stub that records TX frames and serves canned RX frames."""

    def __init__(self, responder: Callable[[bytes], bytes]) -> None:
        self.responder = responder
        self.tx_frames: List[bytes] = []
        self._rx_buf = bytearray()
        self.is_open = True

    def reset_input_buffer(self) -> None:
        self._rx_buf.clear()

    def write(self, data: bytes) -> int:
        frame = bytes(data)
        self.tx_frames.append(frame)
        reply = self.responder(frame)
        self._rx_buf.extend(reply)
        return len(frame)

    def flush(self) -> None:
        pass

    def read(self, size: int = 1) -> bytes:
        chunk = bytes(self._rx_buf[:size])
        del self._rx_buf[:size]
        return chunk

    def close(self) -> None:
        self.is_open = False


class TestModbusCRC(unittest.TestCase):
    def test_known_kamoer_frames(self) -> None:
        # C0 05 10 04 FF 00 -> CRC bytes D9 EA (0xEAD9 little-endian)
        frame_enable = append_crc(bytes.fromhex("C0 05 10 04 FF 00"))
        self.assertEqual(frame_enable.hex(" ").upper(), "C0 05 10 04 FF 00 D9 EA")
        self.assertTrue(verify_crc(frame_enable))

        # C0 05 10 01 FF 00 -> CRC bytes C9 EB
        frame_start = append_crc(bytes.fromhex("C0 05 10 01 FF 00"))
        self.assertEqual(frame_start.hex(" ").upper(), "C0 05 10 01 FF 00 C9 EB")
        self.assertTrue(verify_crc(frame_start))

    def test_corrupt_crc_detected(self) -> None:
        frame = bytearray(append_crc(bytes.fromhex("01 03 30 01 00 01")))
        frame[-1] ^= 0xFF
        self.assertFalse(verify_crc(bytes(frame)))
        self.assertFalse(verify_crc(b"\x01\x03"))
        self.assertEqual(modbus_crc16(b"\x01\x03\x00\x00\x00\x01"), 0x0A84)


class TestModbusRTUClient(unittest.TestCase):
    def test_read_write_functions(self) -> None:
        def responder(tx: bytes) -> bytes:
            slave, fc = tx[0], tx[1]
            if fc == 0x01:
                return append_crc(bytes([slave, fc, 1, 0x01]))
            if fc in (0x03, 0x04):
                count = struct.unpack(">H", tx[4:6])[0]
                payload = b"".join(struct.pack(">H", 100 + i) for i in range(count))
                return append_crc(bytes([slave, fc, len(payload)]) + payload)
            if fc in (0x05, 0x06, 0x10):
                return append_crc(tx[:6])
            return b""

        fake = FakeSerial(responder)
        client = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake)

        self.assertEqual(client.read_coils(1, 0x0001, 2), [True, False])
        self.assertEqual(client.read_holding_registers(1, 0x4001, 2), [100, 101])
        self.assertEqual(client.read_input_registers(1, 0x3001, 1), [100])
        client.write_single_coil(1, 0x0001, True)
        client.write_single_register(1, 0x4007, 1500)
        client.write_u32(1, 0x4001, 0x000186A0)  # 100000

        # Verify write_u32 emitted FC 0x10 with [0x0001, 0x86A0]
        last_tx = fake.tx_frames[-1]
        self.assertEqual(last_tx[1], 0x10)
        self.assertEqual(struct.unpack(">HH", last_tx[7:11]), (0x0001, 0x86A0))

    def test_timeout_crc_and_exception_errors(self) -> None:
        # Timeout
        fake_empty = FakeSerial(lambda _tx: b"")
        client = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake_empty)
        with self.assertRaises(ModbusTimeoutError):
            client.read_holding_registers(1, 0x3001, 1)

        # Bad CRC
        bad_reply = bytearray(append_crc(bytes.fromhex("01 03 02 00 01")))
        bad_reply[-1] ^= 0x01
        fake_crc = FakeSerial(lambda _tx: bytes(bad_reply))
        client_crc = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake_crc)
        with self.assertRaises(ModbusCRCError):
            client_crc.read_holding_registers(1, 0x3001, 1)

        # Modbus Exception 0x02 (Illegal Data Address)
        exc_reply = append_crc(bytes([0x01, 0x83, 0x02]))
        fake_exc = FakeSerial(lambda _tx: exc_reply)
        client_exc = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake_exc)
        with self.assertRaises(ModbusExceptionResponse) as ctx:
            client_exc.read_holding_registers(1, 0x9999, 1)
        self.assertEqual(ctx.exception.exception_code, 0x02)


class TestKamoerStepper(unittest.TestCase):
    @staticmethod
    def _echo_responder(tx: bytes) -> bytes:
        slave, fc = tx[0], tx[1]
        if fc in (0x05, 0x06, 0x10):
            return append_crc(tx[:6])
        if fc == 0x01:
            return append_crc(bytes([slave, fc, 1, 0x01]))
        if fc in (0x03, 0x04):
            count = struct.unpack(">H", tx[4:6])[0]
            payload = b"".join(struct.pack(">H", 0x0000) for _ in range(count))
            return append_crc(bytes([slave, fc, len(payload)]) + payload)
        return b""

    def test_kamoer_step_matches_old_main_machine(self) -> None:
        fake = FakeSerial(lambda _tx: b"")  # No reply needed when wait_response=False
        client = ModbusRTUClient(
            "FAKE", inter_frame_delay=0.0, wait_response=False, serial_instance=fake
        )
        motor = KamoerStepper(client, slave_id=1, profile="kamoer_step")
        # Override settle delays to 0 in unit test for speed while preserving write order
        motor.profile = type(motor.profile)(
            **{**motor.profile.__dict__, "speed_settle_s": 0.0, "config_settle_s": 0.0}
        )

        motor.run(rpm=20, cw=True, step_angle=180, subdivision=32)
        motor.start(cw=False)
        motor.stop()

        # Verify exact 6-byte Modbus payloads match old/main_machine.py
        self.assertEqual(fake.tx_frames[0][:6], bytes.fromhex("01 06 00 00 00 B4"))  # stepAngle 180
        self.assertEqual(fake.tx_frames[1][:6], bytes.fromhex("01 06 00 01 00 20"))  # subdiv 32
        self.assertEqual(fake.tx_frames[2][:6], bytes.fromhex("01 06 00 08 00 14"))  # speed 20
        self.assertEqual(fake.tx_frames[3][:6], bytes.fromhex("01 05 00 05 00 00"))  # rev off
        self.assertEqual(fake.tx_frames[4][:6], bytes.fromhex("01 05 00 04 FF 00"))  # fwd run
        self.assertEqual(fake.tx_frames[5][:6], bytes.fromhex("01 05 00 04 00 00"))  # fwd off
        self.assertEqual(fake.tx_frames[6][:6], bytes.fromhex("01 05 00 05 FF 00"))  # rev run
        self.assertEqual(fake.tx_frames[7][:6], bytes.fromhex("01 05 00 04 00 00"))  # fwd stop
        self.assertEqual(fake.tx_frames[8][:6], bytes.fromhex("01 05 00 05 00 00"))  # rev stop

    def test_m3_stp_run_and_stop(self) -> None:
        fake = FakeSerial(self._echo_responder)
        client = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake)
        motor = KamoerStepper(client, slave_id=1, profile="m3_stp")

        motor.run(rpm=60.5, cw=False)
        motor.stop()

        # Sequence: mode=0 (speed), dir=1 (CCW), speed=6050 (u32 @ 0x4001), start=1, stop=0
        self.assertEqual(len(fake.tx_frames), 5)
        self.assertEqual(fake.tx_frames[0][:6], bytes.fromhex("01 05 00 03 00 00"))
        self.assertEqual(fake.tx_frames[1][:6], bytes.fromhex("01 05 00 02 FF 00"))
        self.assertEqual(fake.tx_frames[2][1], 0x10)
        self.assertEqual(struct.unpack(">I", fake.tx_frames[2][7:11])[0], 6050)
        self.assertEqual(fake.tx_frames[3][:6], bytes.fromhex("01 05 00 01 FF 00"))
        self.assertEqual(fake.tx_frames[4][:6], bytes.fromhex("01 05 00 01 00 00"))

    def test_kcm_uip_enables_remote_before_motion(self) -> None:
        fake = FakeSerial(self._echo_responder)
        client = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake)
        motor = KamoerStepper(client, profile="kcm_uip")

        motor.run(rpm=15.0, cw=True)

        # First frame MUST be coil 0x1004 ON for slave 0xC0
        self.assertEqual(fake.tx_frames[0], bytes.fromhex("C0 05 10 04 FF 00 D9 EA"))
        # Direction CW @ 0x1002
        self.assertEqual(fake.tx_frames[1][:6], bytes.fromhex("C0 05 10 02 FF 00"))
        # Speed 15.0 * 10 = 150 @ 0x2001 (FC 0x06)
        self.assertEqual(fake.tx_frames[2][:6], bytes.fromhex("C0 06 20 01 00 96"))
        # Start @ 0x1001
        self.assertEqual(fake.tx_frames[3], bytes.fromhex("C0 05 10 01 FF 00 C9 EB"))

    def test_4460_5_subdivision_and_status(self) -> None:
        fake = FakeSerial(self._echo_responder)
        client = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake)
        motor = KamoerStepper(client, slave_id=2, profile="4460_5")
        motor.set_subdivision(16)
        self.assertEqual(fake.tx_frames[0][:6], bytes.fromhex("02 06 40 03 00 10"))

        status = motor.read_status()
        self.assertEqual(status["slave_id"], 2)
        self.assertEqual(status["profile"], "4460_5")
        self.assertTrue(status["running"])

    def test_scan_bus_detects_data_and_exception_responses(self) -> None:
        def bus_responder(tx: bytes) -> bytes:
            slave = tx[0]
            if slave == 1:
                return append_crc(bytes([1, 0x03, 2, 0x03, 0x58]))
            if slave == 0xC0:
                # Even an exception confirms the slave is present on the RS485 bus
                return append_crc(bytes([0xC0, 0x83, 0x02]))
            return b""

        fake = FakeSerial(bus_responder)
        client = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake)
        found = scan_modbus_bus(client, candidate_ids=[1, 2, 3, 0xC0])
        self.assertEqual(found, [1, 0xC0])

    def test_cli_parser_smoke(self) -> None:
        parser = drive_stepper.build_parser()
        args = parser.parse_args(
            ["--port", "COM4", "--id", "0xC0", "--profile", "kcm_uip", "run", "--rpm", "25"]
        )
        self.assertEqual(args.port, "COM4")
        self.assertEqual(args.id, 192)
        self.assertEqual(args.profile, "kcm_uip")
        self.assertEqual(args.rpm, 25.0)

        set_id_args = parser.parse_args(
            ["--port", "COM4", "--id", "1", "--profile", "4460_5", "set-id", "--new-id", "5", "--save"]
        )
        self.assertEqual(set_id_args.command, "set-id")
        self.assertEqual(set_id_args.new_id, 5)
        self.assertTrue(set_id_args.save)

    def test_change_slave_id(self) -> None:
        fake = FakeSerial(self._echo_responder)
        client = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake)
        motor = KamoerStepper(client, slave_id=1, profile="4460_5")

        reg = motor.change_slave_id(new_slave_id=7, save_to_flash=True)
        self.assertEqual(reg, 0x4001)
        self.assertEqual(motor.slave_id, 7)
        # Frame 0: FC 0x06 reg 0x4001 = 7 on slave 1
        self.assertEqual(fake.tx_frames[0][:6], bytes.fromhex("01 06 40 01 00 07"))
        # Frame 1: FC 0x05 coil 0x0003 = ON on new slave 7
        self.assertEqual(fake.tx_frames[1][:6], bytes.fromhex("07 05 00 03 FF 00"))

        # Profile without default reg_slave_id requires explicit register_addr
        motor_custom = KamoerStepper(client, slave_id=1, profile="kamoer_step")
        with self.assertRaises(ValueError):
            motor_custom.change_slave_id(new_slave_id=3)
        motor_custom.change_slave_id(new_slave_id=3, register_addr=0x0009)
        self.assertEqual(fake.tx_frames[-1][:6], bytes.fromhex("01 06 00 09 00 03"))

    def test_change_slave_id_handles_new_id_reply_and_silent_switch(self) -> None:
        # Case A: Device switches ID immediately and replies using the new ID (0x05)
        def new_id_responder(tx: bytes) -> bytes:
            if tx[1] == 0x06:
                new_id = tx[5]
                return append_crc(bytes([new_id]) + tx[1:6])
            return b""

        fake_new = FakeSerial(new_id_responder)
        client_new = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake_new)
        motor_new = KamoerStepper(client_new, slave_id=1, profile="4460_5")
        motor_new.change_slave_id(new_slave_id=5)
        self.assertEqual(motor_new.slave_id, 5)

        # Case B: Device applies new ID silently on write (timeout), then answers read at new ID
        def silent_then_probe_responder(tx: bytes) -> bytes:
            if tx[0] == 1 and tx[1] == 0x06:
                return b""
            if tx[0] == 6 and tx[1] == 0x03:
                return append_crc(bytes([6, 0x03, 2, 0x00, 0x06]))
            return b""

        fake_silent = FakeSerial(silent_then_probe_responder)
        client_silent = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake_silent)
        motor_silent = KamoerStepper(client_silent, slave_id=1, profile="4460_5")
        motor_silent.change_slave_id(new_slave_id=6)
        self.assertEqual(motor_silent.slave_id, 6)

    def test_gui_app_smoke(self) -> None:
        app = gui_app.KamoerStepperGUI()
        try:
            app.withdraw()
            fake = FakeSerial(self._echo_responder)
            app._client = ModbusRTUClient("FAKE", inter_frame_delay=0.0, serial_instance=fake)
            app.var_profile.set("kcm_uip")
            app._on_profile_changed()
            self.assertEqual(app.var_slave_id.get(), "0xC0")

            app.set_gui_slave_id(4)
            self.assertEqual(app.var_slave_id.get(), "4")

            motor = app._require_motor()
            self.assertIsNotNone(motor)
            assert motor is not None
            motor.run(rpm=20.0, cw=True)
            motor.stop()
            app._drain_ui_queue()
            self.assertGreaterEqual(len(fake.tx_frames), 4)
        finally:
            app._on_close()


if __name__ == "__main__":
    unittest.main()
