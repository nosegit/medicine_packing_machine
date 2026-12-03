"""Self-contained Kamoer stepper Modbus-RTU driver for Raspberry Pi dispenser UI.

Matches the register map and commands from `old/main_machine.py`:
  - FC 0x06, reg 0x0000: step angle (default 180 => 1.80 deg)
  - FC 0x06, reg 0x0001: microstep subdivision (default 32)
  - FC 0x06, reg 0x0008: motor speed (default 20, 0.3s settle)
  - FC 0x05, coil 0x0004: forward run (0xFF00) / stop (0x0000)
  - FC 0x05, coil 0x0005: reverse run (0xFF00) / stop (0x0000)
"""

from __future__ import annotations

import struct
import threading
import time
from typing import List, Optional

import serial
from serial.tools import list_ports


def modbus_crc16(data: bytes) -> int:
    """Compute standard Modbus-RTU CRC-16 (poly 0xA001, init 0xFFFF)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def append_crc(pdu_with_addr: bytes) -> bytes:
    """Append 2-byte little-endian Modbus CRC-16 to an address+PDU frame."""
    return pdu_with_addr + struct.pack("<H", modbus_crc16(pdu_with_addr))


def verify_crc(frame: bytes) -> bool:
    """Return True if frame has at least 4 bytes and valid trailing CRC-16."""
    if len(frame) < 4:
        return False
    expected = modbus_crc16(frame[:-2])
    actual = struct.unpack("<H", frame[-2:])[0]
    return expected == actual


def list_serial_port_devices() -> List[str]:
    """Return sorted serial device names detected by pyserial."""
    return [p.device for p in sorted(list_ports.comports(), key=lambda port: port.device)]


class KamoerStepDriver:
    """Thread-safe Modbus-RTU driver matching `old/main_machine.py`."""

    def __init__(
        self,
        port: str,
        baudrate: int = 9600,
        slave_id: int = 1,
        timeout: float = 1.0,
        wait_response: bool = False,
        speed_settle_s: float = 0.3,
        config_settle_s: float = 0.05,
        inter_frame_delay: float = 0.05,
        serial_instance: Optional[object] = None,
    ) -> None:
        self.port = port
        self.baudrate = baudrate
        self.slave_id = slave_id
        self.wait_response = wait_response
        self.speed_settle_s = speed_settle_s
        self.config_settle_s = config_settle_s
        self.inter_frame_delay = inter_frame_delay
        self._lock = threading.Lock()
        self._last_tx_time = 0.0

        if serial_instance is not None:
            self._serial = serial_instance
            self._owns_serial = False
        else:
            self._serial = serial.Serial(port=port, baudrate=baudrate, timeout=timeout)
            self._owns_serial = True

    def _send_frame(self, payload: bytes) -> None:
        frame = append_crc(payload)
        with self._lock:
            if self.inter_frame_delay > 0 and self._last_tx_time > 0:
                elapsed = time.monotonic() - self._last_tx_time
                if elapsed < self.inter_frame_delay:
                    time.sleep(self.inter_frame_delay - elapsed)

            if self.wait_response:
                reset_fn = getattr(self._serial, "reset_input_buffer", None)
                if callable(reset_fn):
                    reset_fn()

            self._serial.write(frame)  # type: ignore[attr-defined]
            if self.wait_response:
                flush_fn = getattr(self._serial, "flush", None)
                if callable(flush_fn):
                    try:
                        flush_fn()
                    except Exception:
                        pass
            self._last_tx_time = time.monotonic()

            if self.wait_response:
                rx = self._serial.read(8)  # type: ignore[attr-defined]
                if len(rx) < 4:
                    raise TimeoutError(f"No Modbus reply from slave {self.slave_id}")
                if not verify_crc(rx):
                    raise ValueError("Modbus CRC mismatch in reply")

    def _write_coil(self, coil_addr: int, on: bool) -> None:
        val = 0xFF00 if on else 0x0000
        self._send_frame(struct.pack(">BBHH", self.slave_id, 0x05, coil_addr, val))

    def _write_register(self, reg_addr: int, value: int) -> None:
        self._send_frame(struct.pack(">BBHH", self.slave_id, 0x06, reg_addr, value & 0xFFFF))

    def set_step_angle(self, step_angle: int = 180) -> None:
        if not 1 <= step_angle <= 0xFFFF:
            raise ValueError("step_angle must be in 1..65535")
        self._write_register(0x0000, step_angle)
        if self.config_settle_s > 0:
            time.sleep(self.config_settle_s)

    def set_subdivision(self, subdivision: int = 32) -> None:
        if not 1 <= subdivision <= 256:
            raise ValueError("subdivision must be in 1..256")
        self._write_register(0x0001, subdivision)
        if self.config_settle_s > 0:
            time.sleep(self.config_settle_s)

    def set_speed(self, speed: int) -> None:
        if not 1 <= speed <= 0xFFFF:
            raise ValueError("speed must be in 1..65535")
        self._write_register(0x0008, speed)
        if self.speed_settle_s > 0:
            time.sleep(self.speed_settle_s)

    def configure_motor(self, speed: int, step_angle: int = 180, subdivision: int = 32) -> None:
        self.set_step_angle(step_angle)
        self.set_subdivision(subdivision)
        self.set_speed(speed)

    def start(self, cw: bool = True) -> None:
        if cw:
            # Matches old/main_machine.py setForwardRunCmd: single coil 0x0004 = ON
            self._write_coil(0x0004, True)
        else:
            self._write_coil(0x0004, False)
            self._write_coil(0x0005, True)

    def stop(self) -> None:
        self._write_coil(0x0004, False)
        self._write_coil(0x0005, False)

    def close(self) -> None:
        if self._owns_serial and self._serial is not None:
            close_fn = getattr(self._serial, "close", None)
            if callable(close_fn):
                close_fn()
            self._serial = None
