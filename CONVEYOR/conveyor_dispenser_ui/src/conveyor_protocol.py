"""
Arduino Mega conveyors serial protocol controller for station_test_4_conveyor_dispenser firmware.

Protocol (USB Serial 115200, newline terminated):
  PING                     -> PONG STATION_TEST_4_CONVEYOR_DISPENSER FW=4.0
  STATUS                   -> STATUS STATE=... HOME=... ST1=... ...
  SET_SPEED <pwm>          -> OK SET_SPEED <pwm>
  SET_CARRIERS <n>         -> OK SET_CARRIERS <n>
  HOME                     -> OK HOME       ... DONE HOME
  MOVE <n>                 -> OK MOVE <n>   ... DONE MOVE <n>
  STATION <1..4> [count]   -> OK STATION <k> [count] ... DONE STATION <k> [count]
  JOG_LEFT                 -> OK JOG_LEFT   (continuous reverse; stop with STOP)
  JOG_RIGHT                -> OK JOG_RIGHT  (continuous forward; stop with STOP)
  STOP                     -> OK STOP       ... DONE STOP

Includes an offline DEMO_SIMULATOR so the UI sequence can be tested
without any hardware connected.
"""

import queue
import re
import threading
import time
from typing import Callable, List, Optional, Sequence, Tuple

import serial
import serial.tools.list_ports


class ConveyorController:
    DEMO_PORT = "DEMO_SIMULATOR"

    def __init__(
        self,
        port: str = "",
        baudrate: int = 115200,
        timeout: float = 0.5,
        log_callback: Optional[Callable[[str, str], None]] = None,
    ):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.log_callback = log_callback

        self.ser: Optional[serial.Serial] = None
        self._write_lock = threading.Lock()
        self._line_queue: queue.Queue = queue.Queue()
        self._reader_thread: Optional[threading.Thread] = None
        self._reader_running = threading.Event()

        # Demo simulator state
        self._demo_lock = threading.Lock()
        self._demo_token = 0
        self._demo_carriers = 16
        self._demo_speed = 255
        self._demo_state = "IDLE"
        self._demo_settings = {
            "ACCEL": 10,
            "DECEL": 15,
            "FAST_DECEL": 35,
            "RAMP_MS": 10,
            "EDGE_MS": 300,
            "TIMEOUT_MS": 20000,
            "LONG_MS": 1000,
            "SERVO_IDLE": 0,
            "SERVO_TOGGLE": 90,
        }

    def log(self, message: str, level: str = "INFO"):
        if self.log_callback:
            self.log_callback(message, level)
        else:
            print(f"[{level}] {message}")

    @classmethod
    def get_available_ports(cls) -> List[Tuple[str, str]]:
        ports = serial.tools.list_ports.comports()
        detected = [(p.device, p.description) for p in ports]
        detected.append((cls.DEMO_PORT, "Virtual Conveyor (Arduino Mega Simulator)"))
        return detected

    def _is_demo(self) -> bool:
        return self.port == self.DEMO_PORT

    def is_connected(self) -> bool:
        if self._is_demo():
            return True
        return self.ser is not None and self.ser.is_open

    def connect(self, port: Optional[str] = None, baudrate: Optional[int] = None,
                reset_wait: float = 2.0) -> bool:
        if port:
            self.port = port
        if baudrate:
            self.baudrate = baudrate

        if not self.port:
            self.log("No conveyor serial port specified", "ERROR")
            return False

        if self._is_demo():
            self.disconnect()
            with self._demo_lock:
                self._demo_token += 1
                self._demo_state = "IDLE"
            self.log("Connected to Virtual Conveyor Simulator (DEMO)", "INFO")
            return True

        try:
            self.disconnect()
            self.ser = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.05,
                write_timeout=0.5,
                dsrdtr=False,
                rtscts=False,
                xonxoff=False,
            )
            try:
                self.ser.dtr = False
                self.ser.rts = False
            except Exception:
                pass

            # Arduino Mega resets when the port is opened; wait for boot.
            time.sleep(reset_wait)
            try:
                self.ser.reset_input_buffer()
                self.ser.reset_output_buffer()
            except Exception:
                pass

            self._drain_queue()
            self._reader_running.set()
            self._reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
            self._reader_thread.start()
            self.log(f"Connected to conveyor {self.port} at {self.baudrate} baud", "INFO")
            return True
        except serial.SerialException as ex:
            self.ser = None
            self.log(f"Failed to open conveyor port {self.port}: {ex}", "ERROR")
            return False

    def disconnect(self):
        self._reader_running.clear()
        if self._is_demo():
            with self._demo_lock:
                self._demo_token += 1
            self._drain_queue()
            self.log("Disconnected from Virtual Conveyor Simulator", "INFO")
            return

        if self.ser and self.ser.is_open:
            try:
                self.ser.close()
                self.log(f"Disconnected from conveyor {self.port}", "INFO")
            except Exception as ex:
                self.log(f"Error while closing conveyor port: {ex}", "WARN")
        self.ser = None
        if self._reader_thread and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=0.3)
        self._reader_thread = None
        self._drain_queue()

    def _reader_loop(self):
        while self._reader_running.is_set() and self.ser and self.ser.is_open:
            try:
                raw = self.ser.readline()
            except serial.SerialException as ex:
                if self._reader_running.is_set():
                    self.log(f"Conveyor serial read error: {ex}", "ERROR")
                break
            except Exception:
                time.sleep(0.02)
                continue
            if raw:
                text = raw.decode("utf-8", errors="replace").strip()
                if text:
                    self._put_line(text)

    def _put_line(self, text: str):
        self.log(f"<- {text}", "RX")
        self._line_queue.put(text)

    def _drain_queue(self):
        while True:
            try:
                self._line_queue.get_nowait()
            except queue.Empty:
                return

    def _send_line(self, cmd: str):
        cmd = cmd.strip()
        if not cmd:
            return
        if not self.is_connected():
            raise serial.SerialException("Conveyor serial port is not open")

        self.log(f"-> {cmd}", "TX")
        if self._is_demo():
            self._demo_handle(cmd)
            return

        with self._write_lock:
            if not self.ser or not self.ser.is_open:
                raise serial.SerialException("Conveyor serial port is not open")
            self.ser.write((cmd + "\n").encode("utf-8"))
            time.sleep(0.002)

    def send_stop(self):
        """Send STOP without waiting for the response (safe from any thread)."""
        if not self.is_connected():
            return
        try:
            self._send_line("STOP")
        except Exception as ex:
            self.log(f"Failed to send STOP: {ex}", "WARN")

    def stop_and_wait(self, timeout: float = 3.0) -> Tuple[bool, str]:
        """
        Send STOP and wait for the firmware's OK STOP + DONE STOP pair.
        Used for manual jog release so the motion is fully settled before
        another command is issued.
        """
        if not self.is_connected():
            return False, "Not connected"
        try:
            self._drain_queue()
            self._send_line("STOP")
        except serial.SerialException as ex:
            return False, f"Serial Error: {ex}"

        deadline = time.perf_counter() + timeout
        acked = False
        while time.perf_counter() < deadline:
            try:
                line = self._line_queue.get(timeout=0.02)
            except queue.Empty:
                continue
            upper = line.upper().strip()
            if upper.startswith("ERR") or upper.startswith("ERROR"):
                return False, line
            if upper == "DONE STOP":
                return True, line
            if not acked and upper.startswith("OK"):
                acked = True
        return False, "Timeout waiting for DONE STOP"

    def query(
        self,
        cmd: str,
        expected_prefixes: Sequence[str] = ("OK",),
        timeout: Optional[float] = None,
        retries: int = 2,
        retry_delay: float = 0.08,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """Send a command and wait for a matching acknowledgement."""
        if not self.is_connected():
            return False, "Not connected"

        cur_timeout = timeout if timeout is not None else self.timeout
        last_resp = "Timeout"

        for attempt in range(1, retries + 1):
            if stop_event and stop_event.is_set():
                return False, "Stopped"
            if attempt > 1:
                self.log(f"Retry {attempt}/{retries} for: {cmd}", "RETRY")
                time.sleep(retry_delay)

            try:
                self._drain_queue()
                self._send_line(cmd)
                deadline = time.perf_counter() + cur_timeout
                while time.perf_counter() < deadline:
                    if stop_event and stop_event.is_set():
                        return False, "Stopped"
                    try:
                        line = self._line_queue.get(timeout=0.02)
                    except queue.Empty:
                        continue
                    upper = line.upper()
                    if any(upper.startswith(p.upper()) for p in expected_prefixes):
                        return True, line
                    if upper.startswith("ERR"):
                        return False, line
                    last_resp = line
                if last_resp == "Timeout":
                    self.log(f"Timeout waiting for '{cmd}' reply", "WARN")
            except serial.SerialException as ex:
                self.log(f"Conveyor serial error: {ex}", "ERROR")
                return False, f"Serial Error: {ex}"

        return False, last_resp

    def wait_motion(
        self,
        cmd: str,
        done_line: str,
        timeout: float = 60.0,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str]:
        """
        Send a motion command and wait for OK then the exact DONE token.
        Returns (True, done_line) on success, or (False, reason).
        """
        if not self.is_connected():
            return False, "Not connected"

        try:
            self._drain_queue()
            self._send_line(cmd)
        except serial.SerialException as ex:
            return False, f"Serial Error: {ex}"

        deadline = time.perf_counter() + timeout
        acked = False

        while time.perf_counter() < deadline:
            if stop_event and stop_event.is_set():
                return False, "Stopped"
            try:
                line = self._line_queue.get(timeout=0.02)
            except queue.Empty:
                continue

            upper = line.upper().strip()
            if upper.startswith("ERR"):
                return False, line
            if upper.startswith("ERROR"):
                return False, line

            if not acked:
                if upper.startswith("OK"):
                    acked = True
                    continue
                if upper.startswith("DONE"):
                    # Unexpected completion of another command
                    return False, f"Unexpected reply: {line}"
                continue

            if upper == done_line.upper():
                return True, line
            if upper.startswith("DONE STOP"):
                return False, "Stopped by STOP"
            if upper.startswith("DONE"):
                return False, f"Unexpected reply: {line}"

        return False, f"Timeout waiting for {done_line}"

    def get_status(
        self,
        timeout: float = 1.5,
        stop_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, dict]:
        """Request STATUS and parse its KEY=VALUE fields."""
        ok, line = self.query(
            "STATUS",
            expected_prefixes=("STATUS",),
            timeout=timeout,
            retries=1,
            stop_event=stop_event,
        )
        if not ok:
            return False, {}
        data = {}
        for token in line.split()[1:]:
            if "=" in token:
                key, value = token.split("=", 1)
                data[key.upper()] = value
        return True, data

    # ── Demo Simulator ─────────────────────────────────────────────────────
    def _demo_schedule(self, delay: float, line: str, token: int):
        def _fire():
            with self._demo_lock:
                if token != self._demo_token or not self._is_demo():
                    return
            self._put_line(line)
        timer = threading.Timer(delay, _fire)
        timer.daemon = True
        timer.start()

    def _demo_handle(self, cmd: str):
        tokens = cmd.upper().strip().split()
        with self._demo_lock:
            token = self._demo_token

        if tokens[0] == "PING":
            self._put_line("PONG STATION_TEST_4_CONVEYOR_DISPENSER FW=4.0-DEMO")
            return

        if tokens[0] == "STATUS":
            with self._demo_lock:
                st = self._demo_state
                carriers = self._demo_carriers
                speed = self._demo_speed
                settings = dict(self._demo_settings)
            self._put_line(
                f"STATUS STATE={st} HOME=--- ST1=--- ST2=--- ST3=--- ST4=--- "
                f"CARRIERS={carriers} SPEED={speed} PWM=0 TARGET=0 "
                f"ACCEL={settings['ACCEL']} DECEL={settings['DECEL']} "
                f"FAST_DECEL={settings['FAST_DECEL']} RAMP_MS={settings['RAMP_MS']} "
                f"EDGE_MS={settings['EDGE_MS']} TIMEOUT_MS={settings['TIMEOUT_MS']} "
                f"LONG_MS={settings['LONG_MS']} SERVO_IDLE={settings['SERVO_IDLE']} "
                f"SERVO_TOGGLE={settings['SERVO_TOGGLE']}"
            )
            return

        if tokens[0] == "SET_SPEED" and len(tokens) >= 2:
            try:
                val = max(1, min(255, int(tokens[1])))
            except ValueError:
                val = self._demo_speed
            with self._demo_lock:
                self._demo_speed = val
            self._put_line(f"OK SET_SPEED {val}")
            return

        if tokens[0] == "SET_CARRIERS" and len(tokens) >= 2:
            try:
                val = max(1, min(255, int(tokens[1])))
            except ValueError:
                val = self._demo_carriers
            with self._demo_lock:
                self._demo_carriers = val
            self._put_line(f"OK SET_CARRIERS {val}")
            return

        if tokens[0] == "SERVO":
            self._put_line("OK SERVO")
            return

        demo_setting_map = {
            "SET_ACCEL": "ACCEL",
            "SET_DECEL": "DECEL",
            "SET_FAST_DECEL": "FAST_DECEL",
            "SET_RAMP_MS": "RAMP_MS",
            "SET_EDGE_DEBOUNCE": "EDGE_MS",
            "SET_TIMEOUT": "TIMEOUT_MS",
            "SET_LONG_PRESS": "LONG_MS",
            "SET_SERVO_IDLE": "SERVO_IDLE",
            "SET_SERVO_TOGGLE": "SERVO_TOGGLE",
        }
        if tokens[0] in demo_setting_map and len(tokens) >= 2:
            key = demo_setting_map[tokens[0]]
            try:
                val = int(tokens[1])
            except ValueError:
                self._put_line("ERR BAD_RANGE")
                return
            with self._demo_lock:
                self._demo_settings[key] = val
            self._put_line(f"OK {tokens[0]} {val}")
            return

        if tokens[0] == "STOP":
            with self._demo_lock:
                self._demo_token += 1
                new_token = self._demo_token
                self._demo_state = "STOPPING"
            self._put_line("OK STOP")
            self._demo_schedule(0.2, "DONE STOP", new_token)
            return

        if tokens[0] == "HOME" and len(tokens) == 1:
            with self._demo_lock:
                self._demo_state = "HOMING"
            self._put_line("OK HOME")
            self._demo_schedule(0.8, "DONE HOME", token)
            return

        if tokens[0] == "MOVE" and len(tokens) >= 2:
            try:
                n = max(1, int(tokens[1]))
            except ValueError:
                self._put_line("ERR BAD_RANGE")
                return
            with self._demo_lock:
                self._demo_state = "MOVING"
            self._put_line(f"OK MOVE {n}")
            delay = 0.2 + n * 0.3
            self._demo_schedule(delay, f"DONE MOVE {n}", token)
            return

        if tokens[0] == "JOG_LEFT":
            with self._demo_lock:
                self._demo_state = "JOG_LEFT"
            self._put_line("OK JOG_LEFT")
            return

        if tokens[0] == "JOG_RIGHT":
            with self._demo_lock:
                self._demo_state = "JOG_RIGHT"
            self._put_line("OK JOG_RIGHT")
            return

        if tokens[0] == "STATION" and len(tokens) >= 2:
            try:
                k = int(tokens[1])
            except ValueError:
                k = 1
            if k < 1 or k > 4:
                self._put_line("ERR BAD_RANGE")
                return
            count = None
            if len(tokens) >= 3:
                try:
                    count = int(tokens[2])
                except ValueError:
                    self._put_line("ERR BAD_RANGE")
                    return
                if count < 1 or count > 255:
                    self._put_line("ERR BAD_RANGE")
                    return
            with self._demo_lock:
                self._demo_state = "MOVING_STATION"
            if count is None:
                self._put_line(f"OK STATION {k}")
                self._demo_schedule(0.9, f"DONE STATION {k}", token)
            else:
                self._put_line(f"OK STATION {k} {count}")
                self._demo_schedule(
                    0.2 + count * 0.3, f"DONE STATION {k} {count}", token
                )
            return

        self._put_line("ERR UNKNOWN_CMD")
