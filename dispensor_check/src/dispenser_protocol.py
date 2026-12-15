"""
ESP32 Daisy-Chain RS-485 Communication Protocol & Controller
Handles serial bus communication, non-blocking deadline reading, retry mechanisms,
and robust Windows USB-RS485 half-duplex communication without hanging.
"""

import time
import re
import threading
import serial
import serial.tools.list_ports
from typing import Optional, Callable, Dict, Any, List, Tuple
from dataclasses import dataclass


@dataclass
class PingResult:
    board_id: int
    success: bool
    version: Optional[str] = None
    response_time_ms: float = 0.0
    attempts: int = 1
    raw_response: str = ""
    error_msg: str = ""


class RS485BusController:
    """
    Manages half-duplex RS-485 / Serial communication for daisy-chained ESP32 boards.
    Uses non-blocking deadline reads and avoids Windows FTDI FlushFileBuffers hangs.
    """

    def __init__(
        self,
        port: str = "",
        baudrate: int = 9600,
        timeout: float = 0.5,
        line_ending: str = "\n",
        log_callback: Optional[Callable[[str, str], None]] = None,
    ):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.line_ending = line_ending
        self.log_callback = log_callback
        self.ser: Optional[serial.Serial] = None
        self.tolerate_bitflips: bool = True

        # Simulator state
        self._sim_buffer: List[str] = []
        self._sim_attempts: Dict[int, int] = {}
        self._sim_dispense_state: Dict[int, Dict[str, Any]] = {}

    def set_bitflip_tolerance(self, enabled: bool) -> None:
        """Toggle bit-flip / RS-485 line noise tolerance on or off."""
        self.tolerate_bitflips = bool(enabled)

    def log(self, message: str, level: str = "INFO"):
        """Emit a log message if a callback is registered."""
        if self.log_callback:
            self.log_callback(message, level)
        else:
            print(f"[{level}] {message}")

    @staticmethod
    def get_available_ports() -> List[Tuple[str, str]]:
        """
        Enumerate available serial ports.
        Returns list of (device_port, description), e.g. [('COM97', 'USB Serial Port (COM97)')].
        """
        ports = serial.tools.list_ports.comports()
        detected = [(p.device, p.description) for p in ports]
        # Always include demo simulator as an option for offline testing
        detected.append(("DEMO_SIMULATOR", "Virtual Daisy-Chain (Simulated Boards)"))
        return detected

    def connect(self, port: Optional[str] = None, baudrate: Optional[int] = None) -> bool:
        """Open serial connection or initialize virtual simulator."""
        if port:
            self.port = port
        if baudrate:
            self.baudrate = baudrate

        if not self.port:
            self.log("No serial port specified", "ERROR")
            return False

        if self.port.startswith("DEMO_SIMULATOR"):
            self.disconnect()
            self._sim_buffer = []
            self._sim_attempts = {}
            self.log("Connected to Virtual RS-485 Daisy-Chain Simulator (Boards 1-88 online, #7 flaky)", "INFO")
            return True

        try:
            self.disconnect()
            # On Windows USB-RS485 (FTDI / CH340), setting short read timeout and disabling
            # hardware flow control prevents driver hangs.
            self.ser = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.05,       # Non-blocking poll interval
                write_timeout=0.5,  # Avoid write stall
                dsrdtr=False,
                rtscts=False,
                xonxoff=False,
            )
            # Ensure DTR and RTS are deasserted so they don't hold the ESP32 in reset
            try:
                self.ser.dtr = False
                self.ser.rts = False
            except Exception:
                pass

            # Clear buffers
            try:
                self.ser.reset_input_buffer()
                self.ser.reset_output_buffer()
            except Exception:
                pass

            time.sleep(0.05)
            self.log(f"Connected to {self.port} at {self.baudrate} baud", "INFO")
            return True
        except serial.SerialException as ex:
            self.ser = None
            self.log(f"Failed to open port {self.port}: {ex}", "ERROR")
            return False

    def disconnect(self):
        """Close serial connection."""
        if self.port.startswith("DEMO_SIMULATOR"):
            self.log("Disconnected from Virtual Simulator", "INFO")
            self._sim_buffer = []
            return

        if self.ser and self.ser.is_open:
            try:
                self.ser.close()
                self.log(f"Disconnected from {self.port}", "INFO")
            except Exception as ex:
                self.log(f"Error while closing port: {ex}", "WARN")
        self.ser = None

    def is_connected(self) -> bool:
        if self.port.startswith("DEMO_SIMULATOR"):
            return True
        return self.ser is not None and self.ser.is_open

    def send_command(self, cmd_str: str) -> None:
        """
        Send raw command string with line ending.
        Calculates wire transmission time rather than calling ser.flush()
        (which hangs indefinitely on Windows FTDI / USB-RS485 adapters).
        """
        if not self.is_connected():
            raise serial.SerialException("Serial port is not open")

        stripped = cmd_str.strip()
        self.log(f"-> {stripped}", "TX")

        if self.port.startswith("DEMO_SIMULATOR"):
            self._sim_buffer.clear()
            if stripped.startswith("PING_"):
                try:
                    bid = int(stripped.split("_")[1])
                    self._sim_attempts[bid] = self._sim_attempts.get(bid, 0) + 1
                    if 1 <= bid <= 88 or bid in (99, 696):
                        if bid == 7 and self._sim_attempts[bid] == 1:
                            pass  # drop first attempt for board 7
                        else:
                            self._sim_buffer.append(f"ONLINE_{bid}_VER_7.5.0")
                except (ValueError, IndexError):
                    pass
            elif stripped.startswith("GET_VERSION_"):
                try:
                    bid = int(stripped.split("_")[2])
                    self._sim_buffer.append(f"VERSION_{bid}_1.{bid}.0")
                except Exception:
                    pass
            elif stripped.startswith("STATUS_D"):
                bid_str = stripped.replace("STATUS_D", "")
                try:
                    bid = int(bid_str)
                    if bid in self._sim_dispense_state:
                        info = self._sim_dispense_state[bid]
                        elapsed = time.time() - info["start"]
                        target = info["target"]
                        current = min(target, int(elapsed * 2))
                        if current >= target:
                            self._sim_buffer.append(f"STATUS_D{bid}_DONE_{target}")
                        else:
                            self._sim_buffer.append(f"STATUS_D{bid}_BUSY_{current}/{target}")
                    else:
                        self._sim_buffer.append(f"STATUS_D{bid}_IDLE")
                except ValueError:
                    self._sim_buffer.append(f"STATUS_D{bid_str}_IDLE")
            elif stripped.startswith("DISPENSE_"):
                parts = stripped.split("_")
                try:
                    bid = int(parts[1])
                    qty = int(parts[2])
                    self._sim_dispense_state[bid] = {"target": qty, "start": time.time()}
                    self._sim_buffer.append(f"ACK_DISPENSE_{bid}_{qty}")
                except Exception:
                    pass
            elif stripped.startswith("RESET_D"):
                bid = stripped.replace("RESET_D", "")
                try:
                    self._sim_dispense_state.pop(int(bid), None)
                except Exception:
                    pass
                self._sim_buffer.append(f"RESET_DONE_{bid}_BOARD_{bid}_MATCH")
            elif stripped.startswith("CHECK_ID_"):
                bid = stripped.split("_")[2]
                self._sim_buffer.append(f"ID_MATCH_{bid}")
            elif stripped.startswith("GET_BOARD_ID_"):
                try:
                    bid = stripped.split("_")[3]
                    self._sim_buffer.append(f"BOARD_ID_{bid}_{bid}")
                except Exception:
                    pass
            elif stripped.startswith("GET_ID_SOURCE_"):
                try:
                    bid = stripped.split("_")[3]
                    self._sim_buffer.append(f"ID_SOURCE_HARD_{bid}")
                except Exception:
                    pass
            elif stripped.startswith("SET_ID_SOURCE_HARD_"):
                try:
                    bid = stripped.split("_")[4]
                    self._sim_buffer.append(f"ID_SOURCE_SET_HARD_{bid}")
                except Exception:
                    pass
            elif stripped.startswith("SET_ID_SOURCE_BOARD_"):
                try:
                    bid = stripped.split("_")[4]
                    self._sim_buffer.append(f"ID_SOURCE_SET_BOARD_{bid}")
                except Exception:
                    pass
            elif stripped == "SCAN_MISMATCH":
                self._sim_buffer.append("MISMATCH_REPORT_HARD_7_BOARD_4095")
            elif stripped.startswith("SET_LED_"):
                parts = stripped.split("_", 3)
                if len(parts) >= 4:
                    bid = parts[2]
                    tail = parts[3]
                    self._sim_buffer.append(f"ACK_LED_{bid}_{tail}")
                else:
                    self._sim_buffer.append("ACK_LED_1_NORMAL")
            elif stripped.startswith("GET_WIFI_STATUS_"):
                bid = stripped.split("_")[3]
                self._sim_buffer.append(f"WIFI_CONNECTED_{bid}_IP_192.168.1.{100 + int(bid)}")
            return

        if self.ser:
            # Clear residual RX/TX bytes from previous transactions
            try:
                self.ser.reset_input_buffer()
                self.ser.reset_output_buffer()
            except Exception:
                pass

            # Write command with a leading newline preamble to clear any residual
            # line noise sitting in the ESP32's Serial.readStringUntil buffer
            full_cmd = (self.line_ending + stripped + self.line_ending).encode("utf-8")
            self.ser.write(full_cmd)
            # Short yield so write finishes leaving buffer without blocking incoming reply
            time.sleep(0.002)

    @staticmethod
    def _format_raw_rx(buf: bytes) -> str:
        """Format raw received bytes with both decoded text and hex for debugging."""
        raw_text = buf.decode("utf-8", errors="replace").strip()
        hex_str = buf.hex(" ")
        return f"{raw_text!r} ({len(buf)}B, hex: {hex_str})"

    def query(
        self,
        cmd: str,
        expected_pattern: Optional[str] = None,
        timeout: Optional[float] = None,
        retries: int = 3,
        retry_delay: float = 0.08,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str, int]:
        """
        Send command and wait for response using a non-blocking deadline loop.
        Guaranteed to time out accurately and never hang.
        Returns: (success: bool, raw_response: str, attempts_used: int)
        """
        if not self.is_connected():
            return False, "Not connected", 0

        cur_timeout = timeout if timeout is not None else self.timeout
        last_failure_detail = ""

        for attempt in range(1, retries + 1):
            if stop_event and stop_event.is_set():
                return False, "Scan stopped", attempt

            if attempt > 1:
                self.log(f"Retry {attempt}/{retries} for: {cmd}", "RETRY")
                time.sleep(retry_delay)

            try:
                # Flush stale leftover bytes (e.g. bootloader noise or trailing ALERT_MISMATCH from prior command)
                if self.ser and self.ser.is_open:
                    try:
                        self.ser.reset_input_buffer()
                    except Exception:
                        pass

                self.send_command(cmd)

                # Simulated mode handling
                if self.port.startswith("DEMO_SIMULATOR"):
                    time.sleep(0.04)
                    if self._sim_buffer:
                        resp = self._sim_buffer.pop(0)
                        self.log(f"<- {resp}", "RX")
                        return True, resp, attempt
                    else:
                        self.log(
                            f"<- [No reply / Timeout for '{cmd}' | attempt {attempt}/{retries}]: 0B in {cur_timeout:.2f}s",
                            "WARN",
                        )
                        last_failure_detail = f"Timeout (0 bytes in {cur_timeout:.2f}s)"
                        continue  # Timeout in simulation

                # Real hardware non-blocking read loop with deadline
                start_t = time.perf_counter()
                deadline = start_t + cur_timeout
                buf = bytearray()

                while time.perf_counter() < deadline:
                    if stop_event and stop_event.is_set():
                        return False, "Scan stopped", attempt

                    if self.ser and self.ser.in_waiting > 0:
                        chunk = self.ser.read(self.ser.in_waiting)
                        if chunk:
                            buf.extend(chunk)
                            text = buf.decode("utf-8", errors="replace")

                            if expected_pattern:
                                # Check if expected pattern has arrived
                                m = re.search(expected_pattern, text, re.IGNORECASE)
                                if m:
                                    # Wait for the trailing newline delimiter so we don't cut off the version mid-packet
                                    trailing = text[m.end():]
                                    if "\n" in trailing or "\r" in trailing or (time.perf_counter() - start_t) > 0.2:
                                        clean_text = text.strip()
                                        matched_lines = [l.strip() for l in clean_text.splitlines() if re.search(expected_pattern, l, re.IGNORECASE)]
                                        log_line = matched_lines[0] if matched_lines else (clean_text.splitlines() or [""])[0]
                                        self.log(f"<- {log_line}", "RX")
                                        return True, clean_text, attempt
                            else:
                                if b"\n" in buf or b"\r" in buf:
                                    clean_text = text.strip()
                                    self.log(f"<- {clean_text}", "RX")
                                    return True, clean_text, attempt

                    time.sleep(0.01)  # 10ms poll interval

                # Log exact reason for attempt failure: received unparseable/unexpected bytes vs 0 bytes
                if buf:
                    formatted = self._format_raw_rx(bytes(buf))
                    expected_desc = f"/{expected_pattern}/" if expected_pattern else "newline-terminated reply"
                    self.log(
                        f"<- [Decode fail for '{cmd}' | attempt {attempt}/{retries}]: got {formatted}, expected {expected_desc}",
                        "WARN",
                    )
                    last_failure_detail = f"Decode fail: {formatted}"
                else:
                    self.log(
                        f"<- [No reply / Timeout for '{cmd}' | attempt {attempt}/{retries}]: 0B in {cur_timeout:.2f}s",
                        "WARN",
                    )
                    if not last_failure_detail:
                        last_failure_detail = f"Timeout (0 bytes in {cur_timeout:.2f}s)"

            except serial.SerialException as e:
                self.log(f"Serial Error: {e}", "ERROR")
                return False, f"Serial Error: {e}", attempt

        return False, last_failure_detail or "Timeout", retries

    def ping_board(
        self,
        board_id: int,
        retries: int = 3,
        timeout: float = 0.5,
        retry_delay: float = 0.08,
        stop_event: Optional[threading.Event] = None,
    ) -> PingResult:
        """
        Ping a specific board by ID: PING_<id>
        Expected response: ONLINE_<id>_VER_<version>
        Robust against RS-485 bus noise (e.g. leading glitch bytes or trailing ALERT_MISMATCH).
        """
        cmd = f"PING_{board_id}"
        # Tolerant mode matches ONLINE_<id> anywhere on the line; strict mode requires clean prefix
        if self.tolerate_bitflips:
            pattern = rf"ONLINE_{board_id}(?:[^0-9]|$)"
        else:
            pattern = rf"(?:\A|[\r\n])ONLINE_{board_id}(?:_VER_[A-Za-z0-9_.-]+)?"

        start_time = time.perf_counter()
        success, raw_resp, attempts = self.query(
            cmd=cmd,
            expected_pattern=pattern,
            timeout=timeout,
            retries=retries,
            retry_delay=retry_delay,
            stop_event=stop_event,
        )
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0

        version = None
        error_msg = ""
        clean_resp = ""

        if success:
            # Extract clean ONLINE_<id> line for UI display
            online_match = re.search(rf"ONLINE_{board_id}(?:_VER_[A-Za-z0-9_.-]+)?", raw_resp, re.IGNORECASE)
            clean_resp = online_match.group(0).strip() if online_match else f"ONLINE_{board_id}"

            # Extract version from response e.g. ONLINE_3_VER_V7.5
            v_match = re.search(r"VER_([A-Za-z0-9_.-]+)|V([0-9]+(?:\.[0-9]+)*)", raw_resp, re.IGNORECASE)
            if v_match:
                version = (v_match.group(1) or v_match.group(2) or v_match.group(0)).strip()
            else:
                version = "OK"

            # Check if Method B mismatch alert is piggybacked (e.g. ALERT_MISMATCH_HARD_3_BOARD_4095)
            mismatch = re.search(rf"ALERT_MISMATCH_HARD_{board_id}_BOARD_(\d+)", raw_resp)
            if mismatch:
                mux_board_id = mismatch.group(1)
                version = f"{version} (Mux: {mux_board_id})"

            self.log(f"[PASS] Board ID {board_id} responded in {elapsed_ms:.1f}ms (v{version})", "PASS")
        else:
            clean_resp = "Timeout"
            error_msg = raw_resp if raw_resp else "Timeout"
            self.log(f"[FAIL] Board ID {board_id} failed after {attempts} attempts ({error_msg})", "FAIL")

        return PingResult(
            board_id=board_id,
            success=success,
            version=version,
            response_time_ms=elapsed_ms,
            attempts=attempts,
            raw_response=clean_resp,
            error_msg=error_msg,
        )

    # ── Protocol Extension Helpers ───────────────────────────────────────────────

    def get_version(self, board_id: int) -> Tuple[bool, str]:
        """GET_VERSION_<id> -> VERSION_<id>_<version>"""
        pattern = rf"VERSION_{board_id}_([A-Za-z0-9_.-]+)"
        ok, resp, _ = self.query(f"GET_VERSION_{board_id}", expected_pattern=pattern)
        if ok:
            match = re.search(pattern, resp)
            return True, match.group(0).strip() if match else resp.splitlines()[0]
        return False, resp

    def get_status(self, board_id: int) -> Tuple[bool, str]:
        """STATUS_D<id> -> STATUS_D<id>_IDLE / BUSY_<n>/<total> / DONE_<count> / ERROR"""
        pattern = rf"STATUS_D{board_id}_([A-Za-z0-9_/-]+)"
        ok, resp, _ = self.query(f"STATUS_D{board_id}", expected_pattern=pattern)
        if ok:
            match = re.search(pattern, resp)
            return True, match.group(0).strip() if match else resp.splitlines()[0]
        return False, resp

    def dispense(self, board_id: int, quantity: int) -> Tuple[bool, str]:
        """DISPENSE_<id>_<qty> -> ACK_DISPENSE_<id>_<qty>"""
        if self.tolerate_bitflips:
            pattern = rf"(?:ACK|[A-Za-z0-9_@]{{1,6}})?_?DISPENSE_{board_id}_{quantity}"
        else:
            pattern = rf"(?:\A|[\r\n])ACK_DISPENSE_{board_id}_{quantity}"
        ok, resp, _ = self.query(f"DISPENSE_{board_id}_{quantity}", expected_pattern=pattern)
        if ok:
            match = re.search(pattern, resp)
            return True, match.group(0).strip() if match else resp.splitlines()[0]
        return False, resp

    def set_led(self, board_id: int, color_or_mode: str) -> Tuple[bool, str]:
        """
        SET_LED_<id>_<color_or_mode> -> ACK_LED_<id>_<color_or_mode>
        Valid colors: RED, GREEN, BLUE, YELLOW, ORANGE, PURPLE, WHITE, OFF, NORMAL
        """
        cmd = f"SET_LED_{board_id}_{color_or_mode.upper()}"
        if self.tolerate_bitflips:
            pattern = rf"(?:ACK|[A-Za-z0-9_@]{{1,6}})?_?LED_{board_id}"
        else:
            pattern = rf"(?:\A|[\r\n])ACK_LED_{board_id}"
        ok, resp, _ = self.query(cmd, expected_pattern=pattern, timeout=0.7, retries=3)
        if ok:
            match = re.search(rf"(?:ACK|[A-Za-z0-9_@]{{1,6}})?_?LED_{board_id}(?:_[A-Za-z0-9_]+)?", resp, re.IGNORECASE)
            clean_ack = match.group(0).strip() if match else f"ACK_LED_{board_id}_{color_or_mode.upper()}"
            return True, clean_ack
        return False, resp

    def set_all_leds(
        self,
        board_ids: List[int],
        color_or_mode: str,
        delay_between: float = 0.03,
        stop_event: Optional[threading.Event] = None,
    ) -> Dict[int, Tuple[bool, str]]:
        """
        Set LED color or NORMAL mode across all boards sequentially.
        """
        results = {}
        for bid in board_ids:
            if stop_event and stop_event.is_set():
                break
            ok, resp = self.set_led(bid, color_or_mode)
            results[bid] = (ok, resp)
            if delay_between > 0:
                time.sleep(delay_between)
        return results

    def trigger_dispense(self, board_id: int, quantity: int = 5) -> Tuple[bool, str]:
        """
        DISPENSE_<id>_<qty> -> ACK_DISPENSE_<id>_<qty>
        If tolerate_bitflips is True, tolerates leading RS-485 motor inrush glitch bytes
        (e.g. '@BC_DISPENSE_72_5') and recovers if the board is already in BUSY state.
        If tolerate_bitflips is False (Strict QA mode), enforces exact ACK_ prefix and
        does not suppress ERROR_BUSY.
        """
        cmd = f"DISPENSE_{board_id}_{quantity}"
        if self.tolerate_bitflips:
            pattern = rf"(?:ACK|[A-Za-z0-9_@]{{1,6}})?_?DISPENSE_{board_id}_{quantity}"
        else:
            pattern = rf"(?:\A|[\r\n])ACK_DISPENSE_{board_id}_{quantity}"

        ok, resp, _ = self.query(cmd, expected_pattern=pattern, timeout=0.8, retries=2)
        if ok:
            clean_ack = f"ACK_DISPENSE_{board_id}_{quantity}"
            return True, clean_ack

        # If board responded with ERROR_BUSY and noise tolerance is enabled,
        # check if it is already actively dispensing (e.g. from an unacknowledged attempt)
        if self.tolerate_bitflips and "ERROR_BUSY" in resp.upper():
            time.sleep(0.05)
            s_ok, s_state, s_raw = self.get_dispenser_status(board_id)
            if s_ok and s_state == "BUSY":
                self.log(f"Board {board_id} is already actively dispensing ({s_raw}). Resuming test.", "INFO")
                return True, f"ACK_DISPENSE_{board_id}_{quantity}"
            # Otherwise, if it was stuck from an interrupted older test, send RESET_D and retry once
            self.reset_dispenser(board_id)
            time.sleep(0.1)
            ok, resp, _ = self.query(cmd, expected_pattern=pattern, timeout=0.8, retries=2)
            if ok:
                return True, f"ACK_DISPENSE_{board_id}_{quantity}"

        return False, resp

    def get_dispenser_status(self, board_id: int) -> Tuple[bool, str, str]:
        """
        Query STATUS_D<id>.
        Returns (success: bool, state_keyword: str, raw_response: str)
        state_keyword can be: IDLE, BUSY, DONE, ERROR, or UNKNOWN
        """
        cmd = f"STATUS_D{board_id}"
        pattern = rf"STATUS_D{board_id}_([A-Za-z0-9_/-]+)"
        ok, resp, _ = self.query(cmd, expected_pattern=pattern, timeout=0.8, retries=2)
        if not ok:
            return False, "TIMEOUT", resp or "Timeout"

        match = re.search(pattern, resp, re.IGNORECASE)
        if match:
            clean_status = match.group(0).strip()
            state_tail = match.group(1).upper()
            if state_tail.startswith("DONE"):
                return True, "DONE", clean_status
            elif state_tail.startswith("BUSY"):
                return True, "BUSY", clean_status
            elif state_tail.startswith("IDLE"):
                return True, "IDLE", clean_status
            elif state_tail.startswith("ERROR"):
                return True, "ERROR", clean_status
            else:
                return True, state_tail, clean_status

        first_line = resp.splitlines()[0] if resp.splitlines() else (resp or "UNKNOWN")
        return False, "UNKNOWN", first_line

    def reset_dispenser(self, board_id: int) -> Tuple[bool, str]:
        """
        RESET_D<id> -> RESET_DONE_<newActiveId>_BOARD_<boardId>_MATCH / _MISMATCH
        Stops motor and resets counters.
        """
        cmd = f"RESET_D{board_id}"
        if self.tolerate_bitflips:
            pattern = rf"(?:RESET_DONE|[A-Za-z0-9_@]*?DONE)_{board_id}"
        else:
            pattern = rf"(?:\A|[\r\n])RESET_DONE_{board_id}"
        ok, resp, _ = self.query(cmd, expected_pattern=pattern, timeout=0.8, retries=2)
        return ok, resp

    def check_id(self, board_id: int) -> Tuple[bool, str]:
        """CHECK_ID_<id> -> ID_MATCH_<id> or ID_MISMATCH_..."""
        return self.query(f"CHECK_ID_{board_id}")[:2]

    def get_wifi_status(self, board_id: int) -> Tuple[bool, str]:
        """GET_WIFI_STATUS_<id> -> WIFI_CONNECTED_<id>_IP_<ip> or WIFI_DISCONNECTED_<id>"""
        return self.query(f"GET_WIFI_STATUS_{board_id}")[:2]

    def get_board_id(self, board_id: int) -> Tuple[bool, str]:
        """GET_BOARD_ID_<id> -> BOARD_ID_<id>_<boardID>"""
        return self.query(f"GET_BOARD_ID_{board_id}", expected_pattern=rf"BOARD_ID_{board_id}")[:2]

    def get_id_source(self, board_id: int) -> Tuple[bool, str]:
        """GET_ID_SOURCE_<id> -> ID_SOURCE_HARD_<id> or ID_SOURCE_BOARD_<id>"""
        return self.query(f"GET_ID_SOURCE_{board_id}", expected_pattern=rf"ID_SOURCE_[A-Z]+_{board_id}")[:2]

    def set_id_source_hard(self, board_id: int) -> Tuple[bool, str]:
        """SET_ID_SOURCE_HARD_<id> -> ID_SOURCE_SET_HARD_<newActiveId>"""
        return self.query(f"SET_ID_SOURCE_HARD_{board_id}", expected_pattern=rf"ID_SOURCE_SET_HARD_")[:2]

    def set_id_source_board(self, board_id: int) -> Tuple[bool, str]:
        """SET_ID_SOURCE_BOARD_<id> -> ID_SOURCE_SET_BOARD_<newActiveId>"""
        return self.query(f"SET_ID_SOURCE_BOARD_{board_id}", expected_pattern=rf"ID_SOURCE_SET_BOARD_")[:2]

    def scan_mismatch(self) -> Tuple[bool, str]:
        """SCAN_MISMATCH -> MISMATCH_REPORT_HARD_<hard>_BOARD_<board> (broadcast)"""
        return self.query("SCAN_MISMATCH", timeout=1.0)[:2]
