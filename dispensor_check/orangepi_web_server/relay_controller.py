"""
USB-Serial Controller for the Arduino Uno / Nano Relay Power Module (Pin A5).
Supports real Arduino hardware over pyserial and a DEMO_SIMULATOR mode for testing.
"""

import threading
import time
from typing import Callable, List, Optional, Tuple

import serial
import serial.tools.list_ports


class RelayController:
    """Thread-safe controller for the Arduino Uno/Nano relay connected on pin A5."""

    def __init__(
        self,
        port: str = "",
        baudrate: int = 115200,
        timeout: float = 0.8,
        log_callback: Optional[Callable[[str, str], None]] = None,
    ):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.log_callback = log_callback
        self.ser: Optional[serial.Serial] = None
        self._lock = threading.RLock()
        self._power_on: Optional[bool] = None
        self._sim_power: bool = False
        self._last_error: str = ""

    def log(self, message: str, level: str = "INFO") -> None:
        if self.log_callback:
            self.log_callback(message, level)
        else:
            print(f"[RELAY {level}] {message}")

    @staticmethod
    def get_available_ports() -> List[Tuple[str, str]]:
        """Enumerate serial ports plus the built-in DEMO_SIMULATOR option."""
        ports = serial.tools.list_ports.comports()
        detected = [(p.device, p.description) for p in ports]
        detected.append(("DEMO_SIMULATOR", "Virtual Relay (Simulated Pin A5)"))
        return detected

    @property
    def power_on(self) -> Optional[bool]:
        with self._lock:
            return self._power_on

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    def is_connected(self) -> bool:
        with self._lock:
            if self.port.startswith("DEMO_SIMULATOR"):
                return True
            return self.ser is not None and self.ser.is_open

    def disconnect(self) -> None:
        with self._lock:
            if self.port.startswith("DEMO_SIMULATOR"):
                self._power_on = None
                self.port = ""
                self.log("Disconnected from Virtual Relay Simulator")
                return

            if self.ser and self.ser.is_open:
                try:
                    self.ser.close()
                    self.log(f"Disconnected relay port {self.port}")
                except Exception as ex:
                    self.log(f"Error closing relay port: {ex}", "WARN")
            self.ser = None
            self._power_on = None

    def connect(
        self,
        port: Optional[str] = None,
        baudrate: Optional[int] = None,
        handshake_timeout: float = 3.0,
    ) -> bool:
        """Open serial port and verify the Arduino relay sketch responds."""
        with self._lock:
            if port is not None:
                self.port = port
            if baudrate is not None:
                self.baudrate = baudrate

            self._last_error = ""
            if not self.port:
                self._last_error = "No relay serial port specified"
                self.log(self._last_error, "ERROR")
                return False

            if self.port.startswith("DEMO_SIMULATOR"):
                if self.ser and self.ser.is_open:
                    try:
                        self.ser.close()
                    except Exception:
                        pass
                    self.ser = None
                self._sim_power = False
                self._power_on = False
                self.log("Connected to Virtual Relay Simulator (Pin A5 = OFF)")
                return True

            # Close previous connection cleanly before reopening
            if self.ser and self.ser.is_open:
                try:
                    self.ser.close()
                except Exception:
                    pass
                self.ser = None

            try:
                self.ser = serial.Serial(
                    port=self.port,
                    baudrate=self.baudrate,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=0.05,
                    write_timeout=0.5,
                )
            except serial.SerialException as ex:
                self.ser = None
                self._power_on = None
                self._last_error = f"Failed to open {self.port}: {ex}"
                self.log(self._last_error, "ERROR")
                return False

            # Arduino Uno/Nano resets on DTR when USB serial opens (~1.5-2.0s bootloader).
            # Poll STATUS until the sketch finishes booting and answers.
            deadline = time.perf_counter() + handshake_timeout
            last_probe = 0.0
            buf = bytearray()

            try:
                while time.perf_counter() < deadline:
                    now = time.perf_counter()
                    if now - last_probe >= 0.25:
                        last_probe = now
                        try:
                            self.ser.write(b"\nSTATUS\n")
                        except serial.SerialException as ex:
                            self._last_error = f"Write error on {self.port}: {ex}"
                            break

                    if self.ser.in_waiting > 0:
                        chunk = self.ser.read(self.ser.in_waiting)
                        if chunk:
                            buf.extend(chunk)
                            text = buf.decode("utf-8", errors="replace")
                            parsed = self._parse_power_state(text)
                            if parsed is not None:
                                self._power_on = parsed
                                self.log(
                                    f"Connected to Arduino relay on {self.port} "
                                    f"(power={'ON' if parsed else 'OFF'})"
                                )
                                return True

                    time.sleep(0.02)
            except serial.SerialException as ex:
                self._last_error = f"Serial handshake error: {ex}"

            if not self._last_error:
                self._last_error = (
                    f"No relay response on {self.port} at {self.baudrate} baud. "
                    "Check COM port and ensure arduino_relay_power.ino is uploaded."
                )
            self.log(self._last_error, "ERROR")
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None
            self._power_on = None
            return False

    @staticmethod
    def _parse_power_state(text: str) -> Optional[bool]:
        """Extract power state from Arduino response lines."""
        for line in reversed(text.splitlines()):
            token = line.strip().upper()
            if token == "POWER_STATE_ON":
                return True
            if token == "POWER_STATE_OFF":
                return False
        return None

    def _send_and_read_state(self, command: str) -> Tuple[bool, Optional[bool], str]:
        """Send a relay command and wait for POWER_STATE_ON / POWER_STATE_OFF."""
        with self._lock:
            if not self.is_connected():
                return False, None, "Relay is not connected"

            cmd = command.strip().upper()
            if self.port.startswith("DEMO_SIMULATOR"):
                if cmd == "POWER_ON":
                    self._sim_power = True
                elif cmd == "POWER_OFF":
                    self._sim_power = False
                elif cmd == "POWER_TOGGLE":
                    self._sim_power = not self._sim_power
                elif cmd == "STATUS":
                    pass
                else:
                    return False, self._sim_power, f"Unknown command: {cmd}"

                self._power_on = self._sim_power
                state_str = "POWER_STATE_ON" if self._sim_power else "POWER_STATE_OFF"
                self.log(f"{cmd} -> {state_str}")
                return True, self._sim_power, state_str

            try:
                try:
                    self.ser.reset_input_buffer()
                except Exception:
                    pass

                self.ser.write(f"{cmd}\n".encode("utf-8"))
                deadline = time.perf_counter() + self.timeout
                buf = bytearray()

                while time.perf_counter() < deadline:
                    if self.ser.in_waiting > 0:
                        chunk = self.ser.read(self.ser.in_waiting)
                        if chunk:
                            buf.extend(chunk)
                            text = buf.decode("utf-8", errors="replace")
                            state = self._parse_power_state(text)
                            if state is not None:
                                self._power_on = state
                                clean = "POWER_STATE_ON" if state else "POWER_STATE_OFF"
                                self.log(f"{cmd} -> {clean}")
                                return True, state, clean
                            if "ERR_UNKNOWN_CMD" in text.upper():
                                return False, self._power_on, text.strip()
                    time.sleep(0.01)

                raw = buf.decode("utf-8", errors="replace").strip()
                self._last_error = f"Relay timeout for {cmd}" + (f" ({raw})" if raw else "")
                return False, self._power_on, self._last_error
            except serial.SerialException as ex:
                self._last_error = f"Serial error: {ex}"
                return False, self._power_on, self._last_error

    def set_power(self, on: bool) -> Tuple[bool, Optional[bool], str]:
        """Turn relay power ON (True) or OFF (False)."""
        return self._send_and_read_state("POWER_ON" if on else "POWER_OFF")

    def toggle_power(self) -> Tuple[bool, Optional[bool], str]:
        """Toggle relay power ON <-> OFF."""
        return self._send_and_read_state("POWER_TOGGLE")

    def get_status(self) -> Tuple[bool, Optional[bool], str]:
        """Query current relay power state from Arduino."""
        return self._send_and_read_state("STATUS")
