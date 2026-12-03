"""Minimal Modbus-RTU master over pyserial for USB-to-RS485 adapters."""

from __future__ import annotations

import logging
import struct
import threading
import time
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence

import serial
from serial.tools import list_ports

logger = logging.getLogger(__name__)

MODBUS_EXCEPTIONS = {
    0x01: "Illegal Function",
    0x02: "Illegal Data Address",
    0x03: "Illegal Data Value",
    0x04: "Slave Device Failure",
    0x05: "Acknowledge",
    0x06: "Slave Device Busy",
    0x08: "Memory Parity Error",
    0x0A: "Gateway Path Unavailable",
    0x0B: "Gateway Target Device Failed to Respond",
}


class ModbusError(Exception):
    """Base exception for Modbus-RTU communication errors."""


class ModbusTimeoutError(ModbusError):
    """Raised when the slave does not respond within the timeout."""


class ModbusCRCError(ModbusError):
    """Raised when a received frame fails CRC-16 validation."""


class ModbusExceptionResponse(ModbusError):
    """Raised when the slave returns a Modbus exception frame."""

    def __init__(self, slave_id: int, function_code: int, exception_code: int) -> None:
        self.slave_id = slave_id
        self.function_code = function_code
        self.exception_code = exception_code
        meaning = MODBUS_EXCEPTIONS.get(exception_code, "Unknown Exception")
        super().__init__(
            f"Modbus exception from slave 0x{slave_id:02X} "
            f"(FC=0x{function_code:02X}, code=0x{exception_code:02X}: {meaning})"
        )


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
    crc = modbus_crc16(pdu_with_addr)
    return pdu_with_addr + struct.pack("<H", crc)


def verify_crc(frame: bytes) -> bool:
    """Return True if frame has at least 4 bytes and valid trailing CRC-16."""
    if len(frame) < 4:
        return False
    expected = modbus_crc16(frame[:-2])
    actual = struct.unpack("<H", frame[-2:])[0]
    return expected == actual


def format_hex(data: bytes) -> str:
    """Format bytes as space-separated uppercase hex string."""
    return " ".join(f"{b:02X}" for b in data)


@dataclass
class SerialPortInfo:
    """Summary of an available OS serial port."""

    device: str
    description: str
    hwid: str


def list_serial_ports() -> List[SerialPortInfo]:
    """Return all serial ports detected by pyserial."""
    return [
        SerialPortInfo(
            device=p.device,
            description=p.description or "",
            hwid=p.hwid or "",
        )
        for p in sorted(list_ports.comports(), key=lambda port: port.device)
    ]


def find_usb_rs485_ports() -> List[SerialPortInfo]:
    """Filter serial ports that look like USB-Serial / USB-RS485 adapters."""
    keywords = ("usb", "ch340", "ch341", "ftdi", "cp210", "pl2303", "rs485", "serial")
    matches: List[SerialPortInfo] = []
    for info in list_serial_ports():
        haystack = f"{info.description} {info.hwid}".lower()
        if any(k in haystack for k in keywords) and "amt" not in haystack:
            matches.append(info)
    return matches


class ModbusRTUClient:
    """Thread-safe Modbus-RTU master communicating over pyserial."""

    def __init__(
        self,
        port: str,
        baudrate: int = 9600,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: int = 1,
        timeout: float = 0.5,
        inter_frame_delay: Optional[float] = None,
        rs485_rts_mode: bool = False,
        wait_response: bool = True,
        serial_instance: Optional[serial.SerialBase] = None,
    ) -> None:
        self.port = port
        self.baudrate = baudrate
        self.bytesize = bytesize
        self.parity = parity
        self.stopbits = stopbits
        self.timeout = timeout
        self.wait_response = wait_response
        # Modbus spec requires >= 3.5 char times between frames; clamp to >= 5 ms for USB-RS485 turnaround.
        char_time = 11.0 / max(baudrate, 300)
        self.inter_frame_delay = (
            inter_frame_delay if inter_frame_delay is not None else max(0.005, 3.5 * char_time)
        )
        self._rs485_rts_mode = rs485_rts_mode
        self._lock = threading.Lock()
        self._last_tx_end = 0.0

        if serial_instance is not None:
            self._ser = serial_instance
            self._owns_serial = False
        else:
            self._ser = serial.Serial(
                port=port,
                baudrate=baudrate,
                bytesize=bytesize,
                parity=parity,
                stopbits=stopbits,
                timeout=timeout,
                write_timeout=timeout,
            )
            self._owns_serial = True
            if rs485_rts_mode:
                try:
                    from serial.rs485 import RS485Settings

                    self._ser.rs485_mode = RS485Settings()
                except Exception as exc:
                    logger.warning("Failed to enable RS485 RTS mode on %s: %s", port, exc)

    def close(self) -> None:
        """Close the underlying serial port if owned by this client."""
        if self._owns_serial and getattr(self._ser, "is_open", False):
            self._ser.close()

    def __enter__(self) -> "ModbusRTUClient":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _wait_inter_frame(self) -> None:
        elapsed = time.monotonic() - self._last_tx_end
        if elapsed < self.inter_frame_delay:
            time.sleep(self.inter_frame_delay - elapsed)

    def _read_exact(self, size: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < size:
            chunk = self._ser.read(size - len(chunks))
            if not chunk:
                break
            chunks.extend(chunk)
        return bytes(chunks)

    def _transact(
        self,
        slave_id: int,
        pdu: bytes,
        expected_payload_len: Optional[int],
        accepted_rx_slave_ids: Optional[Sequence[int]] = None,
    ) -> bytes:
        """Send an ADU and return the validated response PDU (excluding slave_id and CRC)."""
        if not 0 <= slave_id <= 247:
            raise ValueError(f"Invalid Modbus slave_id {slave_id}; expected 0..247")

        allowed_rx_ids = set(accepted_rx_slave_ids) if accepted_rx_slave_ids else {slave_id}
        tx_frame = append_crc(bytes([slave_id]) + pdu)
        func_code = pdu[0]

        with self._lock:
            self._wait_inter_frame()
            if hasattr(self._ser, "reset_input_buffer"):
                self._ser.reset_input_buffer()

            logger.debug("TX: %s", format_hex(tx_frame))
            self._ser.write(tx_frame)
            if hasattr(self._ser, "flush"):
                self._ser.flush()
            self._last_tx_end = time.monotonic()

            if slave_id == 0 or (not self.wait_response and func_code in (0x05, 0x06, 0x10)):
                # Broadcast frames receive no reply; fire-and-forget writes skip reply wait.
                return b""

            header = self._read_exact(2)
            if len(header) < 2:
                raise ModbusTimeoutError(
                    f"No response from slave 0x{slave_id:02X} on {self.port} "
                    f"(received {len(header)} bytes: {format_hex(header)})"
                )

            rx_slave, rx_fc = header[0], header[1]
            if rx_fc == (func_code | 0x80):
                rest = self._read_exact(3)  # exception code + 2-byte CRC
                rx_frame = header + rest
                logger.debug("RX: %s", format_hex(rx_frame))
                if len(rx_frame) != 5 or not verify_crc(rx_frame):
                    raise ModbusCRCError(f"Corrupt exception frame: {format_hex(rx_frame)}")
                raise ModbusExceptionResponse(rx_slave, func_code, rx_frame[2])

            if rx_slave not in allowed_rx_ids or rx_fc != func_code:
                trailing = self._ser.read(64) if hasattr(self._ser, "read") else b""
                rx_frame = header + trailing
                logger.debug("RX (unexpected): %s", format_hex(rx_frame))
                raise ModbusError(
                    f"Unexpected header from slave: expected ({sorted(allowed_rx_ids)}, 0x{func_code:02X}), "
                    f"got (0x{rx_slave:02X}, 0x{rx_fc:02X}) in frame [{format_hex(rx_frame)}]"
                )

            if expected_payload_len is not None:
                # payload excludes (slave, fc) already read, includes trailing 2 CRC bytes.
                rest = self._read_exact(expected_payload_len + 2)
                rx_frame = header + rest
            else:
                # Variable-length response (FC 0x01, 0x02, 0x03, 0x04): next byte is byte_count.
                count_bytes = self._read_exact(1)
                if len(count_bytes) < 1:
                    raise ModbusTimeoutError(f"Truncated response from slave 0x{slave_id:02X}")
                byte_count = count_bytes[0]
                rest = self._read_exact(byte_count + 2)
                rx_frame = header + count_bytes + rest

            logger.debug("RX: %s", format_hex(rx_frame))
            if not verify_crc(rx_frame):
                raise ModbusCRCError(f"CRC mismatch in response: {format_hex(rx_frame)}")

            return rx_frame[1:-2]

    # ---- Standard Modbus Function Codes ----

    def read_coils(self, slave_id: int, address: int, count: int = 1) -> List[bool]:
        """FC 0x01: Read `count` coils starting at `address`."""
        if not 1 <= count <= 2000:
            raise ValueError("count must be in 1..2000")
        pdu = struct.pack(">BHH", 0x01, address, count)
        resp = self._transact(slave_id, pdu, expected_payload_len=None)
        byte_count = resp[1]
        data = resp[2 : 2 + byte_count]
        bits: List[bool] = []
        for idx in range(count):
            byte_idx = idx // 8
            bit_idx = idx % 8
            bits.append(bool((data[byte_idx] >> bit_idx) & 0x01))
        return bits

    def read_holding_registers(self, slave_id: int, address: int, count: int = 1) -> List[int]:
        """FC 0x03: Read `count` 16-bit holding registers starting at `address`."""
        if not 1 <= count <= 125:
            raise ValueError("count must be in 1..125")
        pdu = struct.pack(">BHH", 0x03, address, count)
        resp = self._transact(slave_id, pdu, expected_payload_len=None)
        byte_count = resp[1]
        if byte_count != count * 2:
            raise ModbusError(f"Expected {count * 2} bytes, got {byte_count}")
        return list(struct.unpack(f">{count}H", resp[2 : 2 + byte_count]))

    def read_input_registers(self, slave_id: int, address: int, count: int = 1) -> List[int]:
        """FC 0x04: Read `count` 16-bit input registers starting at `address`."""
        if not 1 <= count <= 125:
            raise ValueError("count must be in 1..125")
        pdu = struct.pack(">BHH", 0x04, address, count)
        resp = self._transact(slave_id, pdu, expected_payload_len=None)
        byte_count = resp[1]
        if byte_count != count * 2:
            raise ModbusError(f"Expected {count * 2} bytes, got {byte_count}")
        return list(struct.unpack(f">{count}H", resp[2 : 2 + byte_count]))

    def write_single_coil(self, slave_id: int, address: int, state: bool) -> None:
        """FC 0x05: Write a single coil (`0xFF00` for ON, `0x0000` for OFF)."""
        raw_val = 0xFF00 if state else 0x0000
        pdu = struct.pack(">BHH", 0x05, address, raw_val)
        self._transact(slave_id, pdu, expected_payload_len=4)

    def write_single_register(
        self,
        slave_id: int,
        address: int,
        value: int,
        accepted_rx_slave_ids: Optional[Sequence[int]] = None,
    ) -> None:
        """FC 0x06: Write a single 16-bit holding register."""
        if not 0 <= value <= 0xFFFF:
            raise ValueError(f"Register value {value} out of 16-bit unsigned range 0..65535")
        pdu = struct.pack(">BHH", 0x06, address, value)
        self._transact(
            slave_id,
            pdu,
            expected_payload_len=4,
            accepted_rx_slave_ids=accepted_rx_slave_ids,
        )

    def write_multiple_registers(
        self, slave_id: int, address: int, values: Sequence[int]
    ) -> None:
        """FC 0x10: Write multiple 16-bit holding registers."""
        count = len(values)
        if not 1 <= count <= 123:
            raise ValueError("values length must be in 1..123")
        for val in values:
            if not 0 <= val <= 0xFFFF:
                raise ValueError(f"Register value {val} out of 16-bit unsigned range 0..65535")
        payload = struct.pack(f">BHHB{count}H", 0x10, address, count, count * 2, *values)
        self._transact(slave_id, payload, expected_payload_len=4)

    # ---- Convenience 32-bit Helpers (Big-Endian Word Order) ----

    def write_u32(self, slave_id: int, address: int, value: int) -> None:
        """Write an unsigned 32-bit integer across 2 consecutive registers (high word first)."""
        if not 0 <= value <= 0xFFFFFFFF:
            raise ValueError(f"Value {value} out of 32-bit unsigned range")
        hi = (value >> 16) & 0xFFFF
        lo = value & 0xFFFF
        self.write_multiple_registers(slave_id, address, [hi, lo])

    def read_u32(self, slave_id: int, address: int, input_reg: bool = False) -> int:
        """Read an unsigned 32-bit integer from 2 consecutive registers (high word first)."""
        regs = (
            self.read_input_registers(slave_id, address, 2)
            if input_reg
            else self.read_holding_registers(slave_id, address, 2)
        )
        return ((regs[0] & 0xFFFF) << 16) | (regs[1] & 0xFFFF)
