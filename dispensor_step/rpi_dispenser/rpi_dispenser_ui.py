"""Raspberry Pi Touchscreen UI Test Script for Medicine Pill Dispenser.

Self-contained in the `rpi_dispenser` folder for easy deployment to a Raspberry Pi.
Derived from `old/main_machine.py` with `KamoerStepDriver` + `gpiozero.DigitalInputDevice`,
tailored for Raspberry Pi screens (default 800x480 touch layout + optional fullscreen).
"""

from __future__ import annotations

import argparse
import json
import queue
import threading
import tkinter as tk
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable, Dict, List, Optional

try:
    from .motor_driver import KamoerStepDriver, list_serial_port_devices
except ImportError:  # pragma: no cover - direct script execution on RPi
    from motor_driver import KamoerStepDriver, list_serial_port_devices

try:
    from gpiozero import DigitalInputDevice
except Exception:  # pragma: no cover - optional on non-GPIO hosts
    DigitalInputDevice = None  # type: ignore[assignment]


# Exact defaults from old/main_machine.py
DEFAULT_MOTOR_PORT = "/dev/ttyUSB0"
DEFAULT_SENSOR_PIN = 17  # GPIO 17 (Physical Pin 11)
DEFAULT_MOTOR_ID = 1
DEFAULT_SPEED = 20
DEFAULT_STEP_ANGLE = 180
DEFAULT_SUBDIVISION = 32
DEFAULT_BAUDRATE = 9600
DEFAULT_BOUNCE_TIME = 0.02
DEFAULT_PULL_UP = True
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "dispenser_settings.json"


@dataclass
class DispenserConfig:
    """Hardware pin and Kamoer stepper settings (defaults match old/main_machine.py)."""

    motor_port: str = DEFAULT_MOTOR_PORT
    baudrate: int = DEFAULT_BAUDRATE
    motor_id: int = DEFAULT_MOTOR_ID
    sensor_pin: int = DEFAULT_SENSOR_PIN
    pull_up: bool = DEFAULT_PULL_UP
    bounce_time: float = DEFAULT_BOUNCE_TIME
    step_angle: int = DEFAULT_STEP_ANGLE
    subdivision: int = DEFAULT_SUBDIVISION
    speed: int = DEFAULT_SPEED
    wait_reply: bool = False
    simulation_mode: bool = False
    target_pills: int = 10
    reset_before_dispense: bool = False


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> DispenserConfig:
    """Load saved dispenser settings from JSON, falling back to defaults."""
    cfg = DispenserConfig()
    if not path.is_file():
        return cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return cfg
    if not isinstance(raw, dict):
        return cfg

    valid_fields = {f.name for f in fields(DispenserConfig)}
    for key, val in raw.items():
        if key not in valid_fields:
            continue
        default_val = getattr(cfg, key)
        try:
            if isinstance(default_val, bool):
                setattr(cfg, key, bool(val))
            elif isinstance(default_val, int):
                setattr(cfg, key, int(val))
            elif isinstance(default_val, float):
                setattr(cfg, key, float(val))
            elif isinstance(default_val, str):
                setattr(cfg, key, str(val))
        except (TypeError, ValueError):
            continue
    return cfg


def save_config(config: DispenserConfig, path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Persist dispenser settings to JSON on disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(config), indent=2) + "\n", encoding="utf-8")


class _SimSerial:
    """In-memory serial stub used when Simulation Mode is active."""

    def __init__(self) -> None:
        self.is_open = True
        self.tx_frames: List[bytes] = []

    def reset_input_buffer(self) -> None:
        pass

    def write(self, data: bytes) -> int:
        frame = bytes(data)
        self.tx_frames.append(frame)
        return len(frame)

    def flush(self) -> None:
        pass

    def read(self, _size: int = 1) -> bytes:
        return b""

    def close(self) -> None:
        self.is_open = False


class DispenserController:
    """Thread-safe controller bridging Modbus-RTU motor, GPIO pill sensor, and UI."""

    def __init__(
        self,
        config: Optional[DispenserConfig] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
        on_state_change: Optional[Callable[[], None]] = None,
        driver_factory: Optional[Callable[[DispenserConfig], KamoerStepDriver]] = None,
        sensor_factory: Optional[Callable[[int, bool, float, Callable[[], None]], object]] = None,
    ) -> None:
        self.config = config or DispenserConfig()
        self._on_log = on_log or (lambda _lvl, _msg: None)
        self._on_state_change = on_state_change or (lambda: None)
        self._driver_factory = driver_factory
        self._sensor_factory = sensor_factory

        self._io_lock = threading.Lock()
        self._state_lock = threading.Lock()

        self._motor: Optional[KamoerStepDriver] = None
        self._sensor: Optional[object] = None

        self.motor_connected = False
        self.sensor_connected = False
        self.motor_running = False
        self.total_pills = 0
        self.batch_pills = 0
        self.target_pills = 10
        self.dispense_active = False
        self.dispense_completed = False
        self.last_error = ""

        # Simulation auto-pulse generator state
        self._sim_stop_event = threading.Event()
        self._sim_thread: Optional[threading.Thread] = None

    def _log(self, level: str, message: str) -> None:
        self._on_log(level, message)

    def _notify(self) -> None:
        self._on_state_change()

    def connect(self, new_config: Optional[DispenserConfig] = None) -> None:
        """Connect motor serial driver and GPIO pill sensor with current config."""
        if new_config is not None:
            self.config = new_config

        self.disconnect()
        self.last_error = ""

        # 1. Connect Motor Serial
        try:
            if self._driver_factory is not None:
                motor = self._driver_factory(self.config)
            elif self.config.simulation_mode:
                motor = KamoerStepDriver(
                    port="SIM",
                    baudrate=self.config.baudrate,
                    slave_id=self.config.motor_id,
                    wait_response=False,
                    speed_settle_s=0.0,
                    config_settle_s=0.0,
                    inter_frame_delay=0.0,
                    serial_instance=_SimSerial(),
                )
            else:
                motor = KamoerStepDriver(
                    port=self.config.motor_port,
                    baudrate=self.config.baudrate,
                    slave_id=self.config.motor_id,
                    timeout=1.0,
                    wait_response=self.config.wait_reply,
                )

            with self._io_lock:
                self._motor = motor
                motor.configure_motor(
                    speed=self.config.speed,
                    step_angle=self.config.step_angle,
                    subdivision=self.config.subdivision,
                )
                motor.stop()

            self.motor_connected = True
            self.motor_running = False
            mode_tag = "SIM" if self.config.simulation_mode else self.config.motor_port
            self._log(
                "OK",
                f"Motor connected ({mode_tag}, ID={self.config.motor_id}, "
                f"Angle={self.config.step_angle}, Subdiv={self.config.subdivision}, Speed={self.config.speed})",
            )
        except Exception as exc:
            self.motor_connected = False
            self.last_error = f"Motor error: {exc}"
            self._log("ERR", self.last_error)

        # 2. Connect Sensor
        try:
            if self._sensor_factory is not None:
                self._sensor = self._sensor_factory(
                    self.config.sensor_pin,
                    self.config.pull_up,
                    self.config.bounce_time,
                    self._on_pill_detected,
                )
                self.sensor_connected = True
                self._log("OK", f"Sensor active on GPIO {self.config.sensor_pin}")
            elif self.config.simulation_mode:
                self._sensor = None
                self.sensor_connected = True
                self._log("OK", f"Simulated sensor ready (GPIO {self.config.sensor_pin})")
            else:
                if DigitalInputDevice is None:
                    raise RuntimeError("gpiozero is not installed or unavailable on this OS")
                bounce_arg = None if self.config.bounce_time <= 0 else self.config.bounce_time
                sensor = DigitalInputDevice(
                    self.config.sensor_pin,
                    pull_up=self.config.pull_up,
                    bounce_time=bounce_arg,
                )
                sensor.when_activated = self._on_pill_detected
                self._sensor = sensor
                self.sensor_connected = True
                bounce_desc = "off" if bounce_arg is None else f"{self.config.bounce_time:.3f}s"
                self._log(
                    "OK",
                    f"Sensor active on GPIO {self.config.sensor_pin} "
                    f"(pull_up={self.config.pull_up}, bounce={bounce_desc})",
                )
        except Exception as exc:
            self.sensor_connected = False
            err_msg = f"Sensor error (GPIO {self.config.sensor_pin}): {exc}"
            self.last_error = f"{self.last_error} | {err_msg}".strip(" |")
            self._log("ERR", err_msg)

        self._notify()

    def disconnect(self) -> None:
        """Stop motor & simulation, close sensor and serial port cleanly."""
        self._stop_sim_pulser()

        with self._state_lock:
            self.dispense_active = False
            self.motor_running = False

        if self._motor is not None and self.motor_connected:
            try:
                with self._io_lock:
                    self._motor.stop()
            except Exception:
                pass

        if self._sensor is not None:
            close_fn = getattr(self._sensor, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
            self._sensor = None

        if self._motor is not None:
            try:
                self._motor.close()
            except Exception:
                pass
            self._motor = None

        self.motor_connected = False
        self.sensor_connected = False
        self._notify()

    def _on_pill_detected(self) -> None:
        """GPIO / test callback invoked whenever a pill passes the sensor."""
        should_stop_now = False
        reached_target = 0
        with self._state_lock:
            self.total_pills += 1
            if self.dispense_active:
                self.batch_pills += 1
                if self.batch_pills >= self.target_pills:
                    self.dispense_active = False
                    self.dispense_completed = True
                    reached_target = self.batch_pills
                    should_stop_now = True

        if should_stop_now:
            # Stop motor on a separate thread immediately so the GPIO callback returns fast.
            threading.Thread(
                target=self._stop_on_target_reached,
                args=(reached_target,),
                daemon=True,
            ).start()

        self._notify()

    def _stop_on_target_reached(self, reached_count: int) -> None:
        self._stop_sim_pulser()
        if self._motor is not None and self.motor_connected:
            try:
                with self._io_lock:
                    self._motor.stop()
            except Exception as exc:
                self._log("ERR", f"Auto-stop failed: {exc}")
        with self._state_lock:
            self.motor_running = False
        self._log("OK", f"Dispense complete: reached {reached_count} pill(s). Motor stopped.")
        self._notify()

    def trigger_test_pill(self) -> None:
        """Manually inject one pill pulse (useful in Simulation Mode or UI testing)."""
        self._on_pill_detected()

    def set_speed(self, speed: int) -> None:
        """Update motor speed setting and send FC 0x06 reg 0x0008 if connected."""
        if speed < 1 or speed > 65535:
            raise ValueError("Speed must be between 1 and 65535")
        self.config.speed = speed
        if self._motor is not None and self.motor_connected:
            with self._io_lock:
                self._motor.set_speed(speed)
            self._log("CMD", f"Speed updated to {speed}")
        else:
            self._log("INFO", f"Speed set to {speed} (motor not connected)")
        self._notify()

    def start_continuous(self) -> None:
        """Start continuous forward rotation (clears target dispense mode)."""
        if not self.motor_connected or self._motor is None:
            raise RuntimeError("Motor is not connected. Check Settings or enable Sim Mode.")

        with self._state_lock:
            self.dispense_active = False
            self.dispense_completed = False

        with self._io_lock:
            self._motor.set_speed(self.config.speed)
            self._motor.start(cw=True)

        with self._state_lock:
            self.motor_running = True

        if self.config.simulation_mode:
            self._start_sim_pulser()

        self._log("CMD", f"Motor STARTED (continuous, speed={self.config.speed})")
        self._notify()

    def stop(self) -> None:
        """Immediately stop motor and cancel any active N-pill dispense."""
        self._stop_sim_pulser()
        with self._state_lock:
            was_dispensing = self.dispense_active
            self.dispense_active = False
            self.motor_running = False

        if self._motor is not None and self.motor_connected:
            with self._io_lock:
                self._motor.stop()

        if was_dispensing:
            self._log("CMD", f"Motor STOPPED (batch paused at {self.batch_pills}/{self.target_pills})")
        else:
            self._log("CMD", "Motor STOPPED")
        self._notify()

    def reset_count(self) -> None:
        """Reset pill counter (and batch counter if not mid-dispense) to 0."""
        with self._state_lock:
            self.total_pills = 0
            if not self.dispense_active:
                self.batch_pills = 0
                self.dispense_completed = False
        self._log("EVENT", "Pill counter reset to 0")
        self._notify()

    def dispense_n(self, target_n: int, reset_total: bool = False) -> None:
        """Start dispensing `target_n` pills and auto-stop once sensor counts `target_n`."""
        if target_n < 1:
            raise ValueError("Target pill count N must be >= 1")
        if not self.motor_connected or self._motor is None:
            raise RuntimeError("Motor is not connected. Check Settings or enable Sim Mode.")

        with self._state_lock:
            if reset_total:
                self.total_pills = 0
            self.target_pills = target_n
            self.batch_pills = 0
            self.dispense_completed = False
            self.dispense_active = True

        with self._io_lock:
            self._motor.set_speed(self.config.speed)
            self._motor.start(cw=True)

        with self._state_lock:
            self.motor_running = True

        if self.config.simulation_mode:
            self._start_sim_pulser()

        self._log("CMD", f"Dispensing {target_n} pill(s) at speed={self.config.speed}...")
        self._notify()

    def _start_sim_pulser(self) -> None:
        self._stop_sim_pulser()
        self._sim_stop_event.clear()

        def _worker() -> None:
            while not self._sim_stop_event.is_set():
                interval = max(0.12, min(1.2, 12.0 / max(self.config.speed, 1)))
                if self._sim_stop_event.wait(interval):
                    break
                with self._state_lock:
                    running = self.motor_running
                if not running:
                    break
                self._on_pill_detected()

        self._sim_thread = threading.Thread(target=_worker, daemon=True)
        self._sim_thread.start()

    def _stop_sim_pulser(self) -> None:
        self._sim_stop_event.set()
        if self._sim_thread is not None and self._sim_thread.is_alive():
            if threading.current_thread() is not self._sim_thread:
                self._sim_thread.join(timeout=0.3)
        self._sim_thread = None

    def snapshot(self) -> Dict[str, object]:
        """Return a thread-safe snapshot of current state for the UI."""
        with self._state_lock:
            return {
                "motor_connected": self.motor_connected,
                "sensor_connected": self.sensor_connected,
                "motor_running": self.motor_running,
                "total_pills": self.total_pills,
                "batch_pills": self.batch_pills,
                "target_pills": self.target_pills,
                "dispense_active": self.dispense_active,
                "dispense_completed": self.dispense_completed,
                "speed": self.config.speed,
                "sensor_pin": self.config.sensor_pin,
                "bounce_time": self.config.bounce_time,
                "motor_id": self.config.motor_id,
                "motor_port": self.config.motor_port,
                "simulation_mode": self.config.simulation_mode,
                "last_error": self.last_error,
            }


class TouchNumpadDialog(tk.Toplevel):
    """On-screen touchscreen numeric keypad for Raspberry Pi screens without a keyboard."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        initial_value: str,
        allow_decimal: bool = False,
        on_submit: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.configure(bg="#0f172a")
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()

        self._allow_decimal = allow_decimal
        self._on_submit = on_submit
        self.result: Optional[str] = None
        self._var = tk.StringVar(value=initial_value)
        self._first_key = True

        frame = tk.Frame(self, bg="#0f172a", padx=12, pady=12)
        frame.pack(fill="both", expand=True)

        tk.Label(
            frame,
            text=title,
            bg="#0f172a",
            fg="#94a3b8",
            font=("DejaVu Sans", 11, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        entry = tk.Entry(
            frame,
            textvariable=self._var,
            font=("DejaVu Sans", 22, "bold"),
            justify="right",
            bg="#1e293b",
            fg="#f8fafc",
            insertbackground="#f8fafc",
            relief="flat",
            bd=8,
            width=12,
        )
        entry.pack(fill="x", pady=(0, 10))

        grid = tk.Frame(frame, bg="#0f172a")
        grid.pack()

        keys = [
            ("7", "8", "9", "⌫"),
            ("4", "5", "6", "CLR"),
            ("1", "2", "3", "ESC"),
            ("0", "." if allow_decimal else "00", "OK", ""),
        ]

        for r, row in enumerate(keys):
            for c, label in enumerate(row):
                if not label:
                    continue
                if label == "OK":
                    btn = tk.Button(
                        grid,
                        text="OK",
                        command=self._submit,
                        bg="#16a34a",
                        fg="#ffffff",
                        activebackground="#15803d",
                        activeforeground="#ffffff",
                        font=("DejaVu Sans", 16, "bold"),
                        relief="flat",
                        width=6,
                        height=2,
                    )
                    btn.grid(row=r, column=c, columnspan=2, sticky="nsew", padx=4, pady=4)
                    continue

                bg_col = "#334155" if label not in ("⌫", "CLR", "ESC") else "#475569"
                if label == "ESC":
                    bg_col = "#b91c1c"
                btn = tk.Button(
                    grid,
                    text=label,
                    command=lambda k=label: self._press(k),
                    bg=bg_col,
                    fg="#ffffff",
                    activebackground="#64748b",
                    activeforeground="#ffffff",
                    font=("DejaVu Sans", 16, "bold"),
                    relief="flat",
                    width=6,
                    height=2,
                )
                btn.grid(row=r, column=c, sticky="nsew", padx=4, pady=4)

        self.bind("<Return>", lambda _e: self._submit())
        self.bind("<Escape>", lambda _e: self.destroy())

        self.update_idletasks()
        px = parent.winfo_rootx() + max(20, (parent.winfo_width() - self.winfo_width()) // 2)
        py = parent.winfo_rooty() + max(10, (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{px}+{py}")

    def _press(self, key: str) -> None:
        if key == "ESC":
            self.destroy()
            return
        if key == "CLR":
            self._var.set("")
            self._first_key = False
            return
        if key == "⌫":
            cur = self._var.get()
            self._var.set(cur[:-1])
            self._first_key = False
            return

        cur = "" if self._first_key else self._var.get()
        self._first_key = False
        if key == "." and ("." in cur or not self._allow_decimal):
            return
        self._var.set(cur + key)

    def _submit(self) -> None:
        val = self._var.get().strip()
        if not val:
            return
        try:
            float(val) if self._allow_decimal else int(val)
        except ValueError:
            return
        self.result = val
        if self._on_submit is not None:
            self._on_submit(val)
        self.destroy()


class TouchPortDialog(tk.Toplevel):
    """Touchscreen serial port picker so no keyboard or tiny combobox arrow is needed."""

    COMMON_PORTS = ("/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyACM0", "/dev/ttyAMA0")

    def __init__(
        self,
        parent: tk.Misc,
        current_port: str,
        detected_ports: List[str],
        on_select: Callable[[str], None],
    ) -> None:
        super().__init__(parent)
        self.title("Select Motor Serial Port")
        self.configure(bg="#0f172a")
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()

        frame = tk.Frame(self, bg="#0f172a", padx=14, pady=14)
        frame.pack(fill="both", expand=True)

        tk.Label(
            frame,
            text="TAP TO SELECT SERIAL PORT",
            bg="#0f172a",
            fg="#38bdf8",
            font=("DejaVu Sans", 12, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        seen = []
        for p in [*detected_ports, *self.COMMON_PORTS, current_port]:
            if p and p not in seen:
                seen.append(p)

        for port in seen[:8]:
            is_cur = port == current_port
            tk.Button(
                frame,
                text=f"{port}  {'(Current)' if is_cur else ''}".strip(),
                command=lambda p=port: (on_select(p), self.destroy()),
                bg="#16a34a" if is_cur else "#334155",
                fg="#ffffff",
                activebackground="#475569",
                activeforeground="#ffffff",
                highlightthickness=0,
                relief="flat",
                font=("DejaVu Sans", 13, "bold"),
                width=24,
                pady=8,
            ).pack(fill="x", pady=3)

        tk.Button(
            frame,
            text="CANCEL",
            command=self.destroy,
            bg="#b91c1c",
            fg="#ffffff",
            activebackground="#991b1b",
            activeforeground="#ffffff",
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 12, "bold"),
            pady=8,
        ).pack(fill="x", pady=(8, 0))

        self.update_idletasks()
        px = parent.winfo_rootx() + max(20, (parent.winfo_width() - self.winfo_width()) // 2)
        py = parent.winfo_rooty() + max(10, (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{px}+{py}")


class RpiDispenserApp(tk.Tk):
    """Touchscreen GUI optimized for Raspberry Pi displays (800x480 default)."""

    BG = "#0f172a"
    CARD = "#1e293b"
    CARD_ALT = "#263348"
    FG = "#f8fafc"
    MUTED = "#94a3b8"
    ACCENT = "#38bdf8"
    GREEN = "#16a34a"
    RED = "#dc2626"
    AMBER = "#d97706"
    BLUE = "#0284c7"
    BTN = "#334155"

    def __init__(
        self,
        initial_config: Optional[DispenserConfig] = None,
        fullscreen: bool = False,
        geometry: str = "800x480",
        auto_connect: bool = True,
        hide_cursor: bool = False,
        config_path: Optional[Path] = None,
    ) -> None:
        super().__init__()
        self.title("Medicine Pill Dispenser - RPi UI Test")
        self.geometry(geometry)
        self.minsize(480, 320)
        self.configure(bg=self.BG)
        if hide_cursor:
            self.configure(cursor="none")

        self._fullscreen = fullscreen
        if self._fullscreen:
            self.attributes("-fullscreen", True)

        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        if initial_config is None:
            self._config_path: Optional[Path] = config_path or DEFAULT_CONFIG_PATH
            self._config = load_config(self._config_path)
        else:
            self._config_path = config_path
            self._config = initial_config
        self._speed_debounce_id: Optional[str] = None

        self.controller = DispenserController(
            config=self._config,
            on_log=lambda lvl, msg: self._ui_queue.put(lambda: self._append_log(lvl, msg)),
            on_state_change=lambda: self._ui_queue.put(self._refresh_state_ui),
        )

        # Tk Variables
        self.var_conn_badge = tk.StringVar(value="CONNECTING...")
        self.var_motor_badge = tk.StringVar(value="STOPPED")
        self.var_pill_count = tk.StringVar(value="0")
        self.var_batch_text = tk.StringVar(value=f"Batch: 0 / {self._config.target_pills}")
        self.var_speed = tk.IntVar(value=self._config.speed)
        self.var_target_n = tk.IntVar(value=max(1, self._config.target_pills))
        self.var_reset_before_dispense = tk.BooleanVar(
            value=self._config.reset_before_dispense
        )

        # Settings variables (initialized to defaults from old/main_machine.py)
        self.var_set_port = tk.StringVar(value=self._config.motor_port)
        self.var_set_baud = tk.StringVar(value=str(self._config.baudrate))
        self.var_set_motor_id = tk.StringVar(value=str(self._config.motor_id))
        self.var_set_pin = tk.StringVar(value=str(self._config.sensor_pin))
        self.var_set_pull_up = tk.BooleanVar(value=self._config.pull_up)
        self.var_set_bounce = tk.StringVar(value=f"{self._config.bounce_time:.3f}")
        self.var_set_bounce_ms = tk.StringVar(
            value=f"{int(round(self._config.bounce_time * 1000))} ms"
        )
        self.var_set_step_angle = tk.StringVar(value=str(self._config.step_angle))
        self.var_set_subdiv = tk.StringVar(value=str(self._config.subdivision))
        self.var_set_speed = tk.StringVar(value=str(self._config.speed))
        self.var_set_wait_reply = tk.BooleanVar(value=self._config.wait_reply)
        self.var_set_sim = tk.BooleanVar(value=self._config.simulation_mode)

        self.option_add("*Button.activeForeground", self.FG)
        self.option_add("*Button.activeBackground", "#475569")
        self.option_add("*Button.highlightThickness", 0)
        self.option_add("*Button.takeFocus", 0)

        self._configure_styles()
        self._suppress_autosave = True
        self._build_ui()
        self._suppress_autosave = False
        self._bind_autosave_traces()

        self.bind("<F1>", lambda _e: self.on_dispense_shortcut(10))
        self.bind("<F2>", lambda _e: self.on_dispense_shortcut(20))
        self.bind("<F3>", lambda _e: self.on_dispense_shortcut(30))
        self.bind("<F11>", lambda _e: self.toggle_fullscreen())
        self.bind("<Escape>", lambda _e: self.set_fullscreen(False))
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.after(40, self._drain_ui_queue)
        if auto_connect:
            self.after(100, self.connect_async)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TNotebook", background=self.BG, borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=self.CARD,
            foreground=self.MUTED,
            padding=(16, 11),
            font=("DejaVu Sans", 11, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", self.CARD_ALT)],
            foreground=[("selected", self.FG)],
        )
        style.configure(
            "Pill.Horizontal.TProgressbar",
            troughcolor="#0f172a",
            background=self.ACCENT,
            thickness=14,
        )

    def _build_ui(self) -> None:
        top = tk.Frame(self, bg=self.CARD, height=46, padx=10, pady=6)
        top.pack(fill="x")

        tk.Label(
            top,
            text="PILL DISPENSER TEST UI",
            bg=self.CARD,
            fg=self.FG,
            font=("DejaVu Sans", 12, "bold"),
        ).pack(side="left")

        self.lbl_conn_badge = tk.Label(
            top,
            textvariable=self.var_conn_badge,
            bg="#334155",
            fg=self.FG,
            font=("DejaVu Sans", 9, "bold"),
            padx=10,
            pady=4,
        )
        self.lbl_conn_badge.pack(side="left", padx=(12, 6))

        self.lbl_motor_badge = tk.Label(
            top,
            textvariable=self.var_motor_badge,
            bg="#475569",
            fg=self.FG,
            font=("DejaVu Sans", 9, "bold"),
            padx=10,
            pady=4,
        )
        self.lbl_motor_badge.pack(side="left", padx=4)

        tk.Button(
            top,
            text="EXIT",
            command=self._on_close,
            bg="#475569",
            fg=self.FG,
            activebackground="#64748b",
            activeforeground=self.FG,
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 9, "bold"),
            padx=10,
            pady=4,
        ).pack(side="right", padx=(6, 0))

        self.btn_fullscreen = tk.Button(
            top,
            text="FULLSCREEN" if not self._fullscreen else "WINDOWED",
            command=self.toggle_fullscreen,
            bg=self.BTN,
            fg=self.FG,
            activebackground="#475569",
            activeforeground=self.FG,
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 9, "bold"),
            padx=10,
            pady=4,
        )
        self.btn_fullscreen.pack(side="right", padx=4)

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=6, pady=(4, 6))

        self.tab_control = tk.Frame(self.notebook, bg=self.BG)
        self.tab_pin_debounce = tk.Frame(self.notebook, bg=self.BG)
        self.tab_motor_settings = tk.Frame(self.notebook, bg=self.BG)
        self.tab_log = tk.Frame(self.notebook, bg=self.BG)

        self.notebook.add(self.tab_control, text="  CONTROL  ")
        self.notebook.add(self.tab_pin_debounce, text="  PIN & DEBOUNCE  ")
        self.notebook.add(self.tab_motor_settings, text="  MOTOR SETTINGS  ")
        self.notebook.add(self.tab_log, text="  LOG  ")

        self._build_control_tab()
        self._build_pin_debounce_tab()
        self._build_motor_settings_tab()
        self._build_log_tab()

    def _build_control_tab(self) -> None:
        self.tab_control.columnconfigure(0, weight=5, uniform="col")
        self.tab_control.columnconfigure(1, weight=6, uniform="col")
        self.tab_control.rowconfigure(0, weight=1)

        # --- LEFT COLUMN: Pill Counter + Start/Stop ---
        left = tk.Frame(self.tab_control, bg=self.BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(2, 4), pady=4)
        left.rowconfigure(0, weight=3)
        left.rowconfigure(1, weight=2)
        left.columnconfigure(0, weight=1)

        cnt_card = tk.Frame(left, bg=self.CARD, padx=12, pady=8)
        cnt_card.grid(row=0, column=0, sticky="nsew", pady=(0, 6))

        cnt_hdr = tk.Frame(cnt_card, bg=self.CARD)
        cnt_hdr.pack(fill="x")
        tk.Label(
            cnt_hdr,
            text="PILL COUNT",
            bg=self.CARD,
            fg=self.MUTED,
            font=("DejaVu Sans", 11, "bold"),
        ).pack(side="left")

        self.lbl_pin_hint = tk.Label(
            cnt_hdr,
            text=self._format_pin_hint(self._config.sensor_pin, self._config.bounce_time),
            bg=self.CARD,
            fg=self.ACCENT,
            font=("DejaVu Sans", 10, "bold"),
        )
        self.lbl_pin_hint.pack(side="right")

        tk.Label(
            cnt_card,
            textvariable=self.var_pill_count,
            bg=self.CARD,
            fg="#38bdf8",
            font=("DejaVu Sans", 44, "bold"),
        ).pack(expand=True)

        tk.Label(
            cnt_card,
            textvariable=self.var_batch_text,
            bg=self.CARD,
            fg=self.FG,
            font=("DejaVu Sans", 11, "bold"),
        ).pack(anchor="w")

        self.progress_bar = ttk.Progressbar(
            cnt_card,
            style="Pill.Horizontal.TProgressbar",
            mode="determinate",
            maximum=100,
            value=0,
        )
        self.progress_bar.pack(fill="x", pady=(4, 8))

        cnt_btns = tk.Frame(cnt_card, bg=self.CARD)
        cnt_btns.pack(fill="x")
        cnt_btns.columnconfigure(0, weight=1)
        cnt_btns.columnconfigure(1, weight=1)

        tk.Button(
            cnt_btns,
            text="RESET COUNT",
            command=self.on_reset_count,
            bg="#475569",
            fg=self.FG,
            activebackground="#64748b",
            activeforeground=self.FG,
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=8,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))

        tk.Button(
            cnt_btns,
            text="+1 TEST PILL",
            command=self.controller.trigger_test_pill,
            bg=self.BTN,
            fg=self.ACCENT,
            activebackground="#475569",
            activeforeground=self.ACCENT,
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=8,
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        # Manual Start / Stop Card
        run_card = tk.Frame(left, bg=self.CARD, padx=12, pady=8)
        run_card.grid(row=1, column=0, sticky="nsew")
        run_card.columnconfigure(0, weight=1)
        run_card.columnconfigure(1, weight=1)
        run_card.rowconfigure(1, weight=1)

        tk.Label(
            run_card,
            text="MANUAL MOTOR CONTROL",
            bg=self.CARD,
            fg=self.MUTED,
            font=("DejaVu Sans", 10, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

        tk.Button(
            run_card,
            text="START",
            command=self.on_start_motor,
            bg=self.GREEN,
            fg="#ffffff",
            activebackground="#15803d",
            activeforeground="#ffffff",
            relief="flat",
            font=("DejaVu Sans", 18, "bold"),
        ).grid(row=1, column=0, sticky="nsew", padx=(0, 5))

        tk.Button(
            run_card,
            text="STOP",
            command=self.on_stop_motor,
            bg=self.RED,
            fg="#ffffff",
            activebackground="#b91c1c",
            activeforeground="#ffffff",
            relief="flat",
            font=("DejaVu Sans", 18, "bold"),
        ).grid(row=1, column=1, sticky="nsew", padx=(5, 0))

        # --- RIGHT COLUMN: Speed Change + Dispense N & Shortcuts ---
        right = tk.Frame(self.tab_control, bg=self.BG)
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 2), pady=4)
        right.rowconfigure(0, weight=4)
        right.rowconfigure(1, weight=5)
        right.columnconfigure(0, weight=1)

        # Speed Card
        spd_card = tk.Frame(right, bg=self.CARD, padx=12, pady=8)
        spd_card.grid(row=0, column=0, sticky="nsew", pady=(0, 6))

        spd_top = tk.Frame(spd_card, bg=self.CARD)
        spd_top.pack(fill="x")
        tk.Label(
            spd_top,
            text="SPEED",
            bg=self.CARD,
            fg=self.MUTED,
            font=("DejaVu Sans", 11, "bold"),
        ).pack(side="left")

        self.btn_speed_val = tk.Button(
            spd_top,
            textvariable=self.var_speed,
            command=self._open_speed_numpad,
            bg=self.CARD_ALT,
            fg=self.ACCENT,
            activebackground="#334155",
            activeforeground=self.ACCENT,
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 16, "bold"),
            padx=12,
            pady=1,
        )
        self.btn_speed_val.pack(side="right")

        spd_step = tk.Frame(spd_card, bg=self.CARD)
        spd_step.pack(fill="x", pady=4)
        for i, delta in enumerate((-10, -5, -1, 1, 5, 10)):
            spd_step.columnconfigure(i, weight=1)
            tk.Button(
                spd_step,
                text=f"{delta:+d}",
                command=lambda d=delta: self._nudge_speed(d),
                bg=self.BTN,
                fg=self.FG,
                activebackground="#475569",
                relief="flat",
                font=("DejaVu Sans", 10, "bold"),
                pady=5,
            ).grid(row=0, column=i, sticky="ew", padx=2)

        self.speed_scale = tk.Scale(
            spd_card,
            from_=1,
            to=120,
            orient="horizontal",
            variable=self.var_speed,
            showvalue=False,
            bg=self.CARD,
            fg=self.FG,
            troughcolor="#0f172a",
            activebackground=self.ACCENT,
            highlightthickness=0,
            sliderlength=40,
            width=26,
            command=self._on_speed_slider,
        )
        self.speed_scale.pack(fill="x", pady=(0, 4))

        spd_presets = tk.Frame(spd_card, bg=self.CARD)
        spd_presets.pack(fill="x")
        for i, val in enumerate((10, 20, 30, 50, 80)):
            spd_presets.columnconfigure(i, weight=1)
            tk.Button(
                spd_presets,
                text=f"{val}",
                command=lambda v=val: self.apply_speed(v),
                bg=self.CARD_ALT,
                fg=self.FG,
                activebackground="#475569",
                relief="flat",
                font=("DejaVu Sans", 9, "bold"),
                pady=3,
            ).grid(row=0, column=i, sticky="ew", padx=2)

        # Dispense N Pills + 10/20/30 Shortcuts Card
        disp_card = tk.Frame(right, bg=self.CARD, padx=12, pady=8)
        disp_card.grid(row=1, column=0, sticky="nsew")

        disp_top = tk.Frame(disp_card, bg=self.CARD)
        disp_top.pack(fill="x")
        tk.Label(
            disp_top,
            text="DISPENSE PILLS",
            bg=self.CARD,
            fg=self.MUTED,
            font=("DejaVu Sans", 11, "bold"),
        ).pack(side="left")

        self._make_touch_toggle(
            disp_top,
            self.var_reset_before_dispense,
            "Auto-Reset",
            on_color=self.BLUE,
            pady=4,
            padx=8,
            font=("DejaVu Sans", 9, "bold"),
        ).pack(side="right")

        # One-tap quick dispense shortcuts: 10, 20, 30 pills
        shortcut_row = tk.Frame(disp_card, bg=self.CARD)
        shortcut_row.pack(fill="x", pady=(4, 5))
        for i, amount in enumerate((10, 20, 30)):
            shortcut_row.columnconfigure(i, weight=1)
            tk.Button(
                shortcut_row,
                text=f"DISP {amount}",
                command=lambda amt=amount: self.on_dispense_shortcut(amt),
                bg=self.BLUE,
                fg="#ffffff",
                activebackground="#0369a1",
                activeforeground="#ffffff",
                relief="flat",
                font=("DejaVu Sans", 12, "bold"),
                pady=7,
            ).grid(row=0, column=i, sticky="ew", padx=3 if i == 1 else 0)

        n_row = tk.Frame(disp_card, bg=self.CARD)
        n_row.pack(fill="x", pady=(0, 5))
        for i in range(5):
            n_row.columnconfigure(i, weight=1)

        tk.Button(
            n_row,
            text="-10",
            command=lambda: self._nudge_target(-10),
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=5,
        ).grid(row=0, column=0, sticky="ew", padx=2)

        tk.Button(
            n_row,
            text="-1",
            command=lambda: self._nudge_target(-1),
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=5,
        ).grid(row=0, column=1, sticky="ew", padx=2)

        tk.Button(
            n_row,
            textvariable=self.var_target_n,
            command=self._open_target_numpad,
            bg=self.CARD_ALT,
            fg="#fbbf24",
            activebackground="#334155",
            activeforeground="#fbbf24",
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 16, "bold"),
            pady=1,
        ).grid(row=0, column=2, sticky="ew", padx=4)

        tk.Button(
            n_row,
            text="+1",
            command=lambda: self._nudge_target(1),
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=5,
        ).grid(row=0, column=3, sticky="ew", padx=2)

        tk.Button(
            n_row,
            text="+10",
            command=lambda: self._nudge_target(10),
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=5,
        ).grid(row=0, column=4, sticky="ew", padx=2)

        tk.Button(
            disp_card,
            text="DISPENSE N PILLS",
            command=self.on_dispense_n,
            bg=self.AMBER,
            fg="#ffffff",
            activebackground="#b45309",
            activeforeground="#ffffff",
            relief="flat",
            font=("DejaVu Sans", 14, "bold"),
            pady=8,
        ).pack(fill="both", expand=True)

    def _build_pin_debounce_tab(self) -> None:
        container = tk.Frame(self.tab_pin_debounce, bg=self.BG, padx=10, pady=8)
        container.pack(fill="both", expand=True)
        container.columnconfigure(0, weight=1, uniform="pcol")
        container.columnconfigure(1, weight=1, uniform="pcol")
        container.rowconfigure(0, weight=1)

        # Left card: Sensor GPIO Pin & Pull-Up
        pin_card = tk.Frame(container, bg=self.CARD, padx=12, pady=10)
        pin_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        tk.Label(
            pin_card,
            text="SENSOR GPIO PIN (BCM)",
            bg=self.CARD,
            fg=self.ACCENT,
            font=("DejaVu Sans", 11, "bold"),
        ).pack(anchor="w")

        tk.Label(
            pin_card,
            text="Default: GPIO 17 (Physical Pin 11)",
            bg=self.CARD,
            fg=self.MUTED,
            font=("DejaVu Sans", 9),
        ).pack(anchor="w", pady=(2, 8))

        pin_row = tk.Frame(pin_card, bg=self.CARD)
        pin_row.pack(fill="x", pady=4)
        for i in range(3):
            pin_row.columnconfigure(i, weight=1)

        tk.Button(
            pin_row,
            text="-1",
            command=lambda: self._nudge_pin(-1),
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 14, "bold"),
            pady=8,
        ).grid(row=0, column=0, sticky="ew", padx=3)

        tk.Button(
            pin_row,
            textvariable=self.var_set_pin,
            command=lambda: self._open_var_numpad("Sensor GPIO Pin (0..27)", self.var_set_pin, False),
            bg=self.CARD_ALT,
            fg=self.ACCENT,
            activebackground="#334155",
            activeforeground=self.ACCENT,
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 22, "bold"),
            pady=2,
        ).grid(row=0, column=1, sticky="ew", padx=3)

        tk.Button(
            pin_row,
            text="+1",
            command=lambda: self._nudge_pin(1),
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 14, "bold"),
            pady=8,
        ).grid(row=0, column=2, sticky="ew", padx=3)

        pin_presets = tk.Frame(pin_card, bg=self.CARD)
        pin_presets.pack(fill="x", pady=(8, 8))
        for i, (gpio_num, label) in enumerate(
            ((17, "GPIO 17"), (27, "GPIO 27"), (22, "GPIO 22"), (23, "GPIO 23"))
        ):
            pin_presets.columnconfigure(i, weight=1)
            tk.Button(
                pin_presets,
                text=label,
                command=lambda p=gpio_num: self.var_set_pin.set(str(p)),
                bg=self.CARD_ALT,
                fg=self.FG,
                activebackground="#475569",
                relief="flat",
                font=("DejaVu Sans", 9, "bold"),
                pady=6,
            ).grid(row=0, column=i, sticky="ew", padx=2)

        self._make_touch_toggle(
            pin_card,
            self.var_set_pull_up,
            "Sensor Pull-Up (pull_up=True)",
            on_color=self.GREEN,
            pady=8,
            padx=10,
            font=("DejaVu Sans", 10, "bold"),
        ).pack(fill="x", pady=(8, 0))

        # Right card: Debounce Time
        deb_card = tk.Frame(container, bg=self.CARD, padx=12, pady=10)
        deb_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        deb_hdr = tk.Frame(deb_card, bg=self.CARD)
        deb_hdr.pack(fill="x")
        tk.Label(
            deb_hdr,
            text="DEBOUNCE TIME",
            bg=self.CARD,
            fg=self.ACCENT,
            font=("DejaVu Sans", 11, "bold"),
        ).pack(side="left")
        tk.Label(
            deb_hdr,
            text="Default: 20 ms (0.020 s)",
            bg=self.CARD,
            fg=self.MUTED,
            font=("DejaVu Sans", 9),
        ).pack(side="right")

        deb_disp = tk.Frame(deb_card, bg=self.CARD_ALT, padx=10, pady=6)
        deb_disp.pack(fill="x", pady=(8, 6))
        tk.Button(
            deb_disp,
            textvariable=self.var_set_bounce_ms,
            command=self._open_debounce_ms_numpad,
            bg=self.CARD_ALT,
            fg="#fbbf24",
            activebackground="#334155",
            activeforeground="#fbbf24",
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 22, "bold"),
        ).pack(side="left", expand=True, fill="x")
        tk.Label(
            deb_disp,
            textvariable=self.var_set_bounce,
            bg=self.CARD_ALT,
            fg=self.MUTED,
            font=("DejaVu Sans", 11, "bold"),
            padx=6,
        ).pack(side="right")
        tk.Label(
            deb_disp,
            text="sec:",
            bg=self.CARD_ALT,
            fg=self.MUTED,
            font=("DejaVu Sans", 10),
        ).pack(side="right")

        deb_step = tk.Frame(deb_card, bg=self.CARD)
        deb_step.pack(fill="x", pady=4)
        for i, delta_ms in enumerate((-10, -5, -1, 1, 5, 10)):
            deb_step.columnconfigure(i, weight=1)
            tk.Button(
                deb_step,
                text=f"{delta_ms:+d}",
                command=lambda d=delta_ms: self._nudge_bounce_ms(d),
                bg=self.BTN,
                fg=self.FG,
                activebackground="#475569",
                relief="flat",
                font=("DejaVu Sans", 11, "bold"),
                pady=8,
            ).grid(row=0, column=i, sticky="ew", padx=2)

        deb_presets = tk.Frame(deb_card, bg=self.CARD)
        deb_presets.pack(fill="x", pady=(6, 0))
        for i, (ms_val, label) in enumerate(
            ((0, "Off"), (5, "5ms"), (10, "10ms"), (20, "20ms"), (50, "50ms"), (100, "100ms"))
        ):
            deb_presets.columnconfigure(i, weight=1)
            tk.Button(
                deb_presets,
                text=label,
                command=lambda m=ms_val: self._set_bounce_ms(m),
                bg=self.CARD_ALT,
                fg=self.FG,
                activebackground="#475569",
                relief="flat",
                font=("DejaVu Sans", 9, "bold"),
                pady=6,
            ).grid(row=0, column=i, sticky="ew", padx=2)

        btn_row = tk.Frame(container, bg=self.BG)
        btn_row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        btn_row.columnconfigure(0, weight=2)
        btn_row.columnconfigure(1, weight=1)
        btn_row.columnconfigure(2, weight=1)

        tk.Button(
            btn_row,
            text="APPLY & SAVE",
            command=self.on_apply_settings,
            bg=self.GREEN,
            fg="#ffffff",
            activebackground="#15803d",
            relief="flat",
            font=("DejaVu Sans", 12, "bold"),
            pady=10,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        tk.Button(
            btn_row,
            text="RESET SENSOR DEFAULTS",
            command=self.on_reset_sensor_defaults,
            bg=self.BTN,
            fg=self.FG,
            activebackground="#475569",
            relief="flat",
            font=("DejaVu Sans", 10, "bold"),
            pady=10,
        ).grid(row=0, column=1, sticky="ew", padx=3)

        tk.Button(
            btn_row,
            text="DISCONNECT",
            command=self.on_disconnect,
            bg=self.RED,
            fg="#ffffff",
            activebackground="#b91c1c",
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=10,
        ).grid(row=0, column=2, sticky="ew", padx=(6, 0))

    def _build_motor_settings_tab(self) -> None:
        container = tk.Frame(self.tab_motor_settings, bg=self.BG, padx=10, pady=8)
        container.pack(fill="both", expand=True)
        container.columnconfigure(0, weight=1, uniform="mcol")
        container.columnconfigure(1, weight=1, uniform="mcol")
        container.rowconfigure(0, weight=1)

        conn_card = tk.Frame(container, bg=self.CARD, padx=12, pady=10)
        conn_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        conn_card.columnconfigure(1, weight=1)

        tk.Label(
            conn_card,
            text="MOTOR SERIAL & ADDRESS",
            bg=self.CARD,
            fg=self.ACCENT,
            font=("DejaVu Sans", 11, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

        tk.Label(
            conn_card, text="Motor Port:", bg=self.CARD, fg=self.FG, font=("DejaVu Sans", 10)
        ).grid(row=1, column=0, sticky="w", pady=6)
        tk.Button(
            conn_card,
            textvariable=self.var_set_port,
            command=self._open_port_picker,
            bg="#0f172a",
            fg=self.ACCENT,
            activebackground="#334155",
            activeforeground=self.ACCENT,
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=7,
        ).grid(row=1, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(
            conn_card,
            text="Ports...",
            command=self._open_port_picker,
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 10, "bold"),
            padx=10,
            pady=7,
        ).grid(row=1, column=2, pady=6)

        self._add_setting_numpad_row(conn_card, 2, "Baud Rate:", self.var_set_baud, False)
        self._add_setting_numpad_row(conn_card, 3, "Motor ID:", self.var_set_motor_id, False)

        port_presets = tk.Frame(conn_card, bg=self.CARD)
        port_presets.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        for i, p_name in enumerate(("/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyACM0")):
            port_presets.columnconfigure(i, weight=1)
            tk.Button(
                port_presets,
                text=p_name.replace("/dev/", ""),
                command=lambda p=p_name: self.var_set_port.set(p),
                bg=self.CARD_ALT,
                fg=self.FG,
                activebackground="#475569",
                relief="flat",
                font=("DejaVu Sans", 9, "bold"),
                pady=6,
            ).grid(row=0, column=i, sticky="ew", padx=2)

        motor_card = tk.Frame(container, bg=self.CARD, padx=12, pady=10)
        motor_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        motor_card.columnconfigure(1, weight=1)

        tk.Label(
            motor_card,
            text="STEPPER PARAMETERS & MODE",
            bg=self.CARD,
            fg=self.ACCENT,
            font=("DejaVu Sans", 11, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

        self._add_setting_numpad_row(
            motor_card, 1, "Step Angle:", self.var_set_step_angle, False, note="180 = 1.80 deg"
        )
        self._add_setting_numpad_row(motor_card, 2, "Subdivision:", self.var_set_subdiv, False)
        self._add_setting_numpad_row(motor_card, 3, "Default Speed:", self.var_set_speed, False)

        self._make_touch_toggle(
            motor_card,
            self.var_set_wait_reply,
            "Wait Modbus Reply",
            on_color=self.BLUE,
            pady=7,
            padx=10,
            font=("DejaVu Sans", 10, "bold"),
        ).grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 4))

        self._make_touch_toggle(
            motor_card,
            self.var_set_sim,
            "Simulation Mode",
            on_color=self.AMBER,
            pady=7,
            padx=10,
            font=("DejaVu Sans", 10, "bold"),
        ).grid(row=5, column=0, columnspan=3, sticky="ew", pady=4)

        btn_row = tk.Frame(container, bg=self.BG)
        btn_row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        btn_row.columnconfigure(0, weight=2)
        btn_row.columnconfigure(1, weight=1)
        btn_row.columnconfigure(2, weight=1)

        tk.Button(
            btn_row,
            text="APPLY, SAVE & RECONNECT",
            command=self.on_apply_settings,
            bg=self.GREEN,
            fg="#ffffff",
            activebackground="#15803d",
            relief="flat",
            font=("DejaVu Sans", 12, "bold"),
            pady=10,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        tk.Button(
            btn_row,
            text="RESET ALL DEFAULTS",
            command=self.on_reset_defaults,
            bg=self.BTN,
            fg=self.FG,
            activebackground="#475569",
            relief="flat",
            font=("DejaVu Sans", 10, "bold"),
            pady=10,
        ).grid(row=0, column=1, sticky="ew", padx=3)

        tk.Button(
            btn_row,
            text="DISCONNECT",
            command=self.on_disconnect,
            bg=self.RED,
            fg="#ffffff",
            activebackground="#b91c1c",
            relief="flat",
            font=("DejaVu Sans", 11, "bold"),
            pady=10,
        ).grid(row=0, column=2, sticky="ew", padx=(6, 0))

    def _make_touch_toggle(
        self,
        parent: tk.Misc,
        var: tk.BooleanVar,
        prefix: str,
        on_color: str,
        **btn_kwargs: object,
    ) -> tk.Checkbutton:
        """Large finger-friendly ON/OFF toggle button bound to a BooleanVar."""
        btn = tk.Checkbutton(
            parent,
            variable=var,
            indicatoron=False,
            fg="#ffffff",
            activeforeground="#ffffff",
            selectcolor=on_color,
            highlightthickness=0,
            relief="flat",
            bd=0,
            **btn_kwargs,
        )

        def _sync(*_args: object) -> None:
            on = bool(var.get())
            btn.configure(
                text=f"{prefix}: {'ON' if on else 'OFF'}",
                bg=on_color if on else self.BTN,
                activebackground=on_color if on else "#475569",
            )

        var.trace_add("write", _sync)
        _sync()
        return btn

    def _add_setting_numpad_row(
        self,
        parent: tk.Frame,
        row: int,
        label: str,
        var: tk.StringVar,
        allow_decimal: bool,
        note: str = "",
    ) -> None:
        label_text = f"{label}\n{note}" if note else label
        tk.Label(
            parent, text=label_text, bg=self.CARD, fg=self.FG, font=("DejaVu Sans", 10), justify="left"
        ).grid(row=row, column=0, sticky="w", pady=4)

        tk.Button(
            parent,
            textvariable=var,
            command=lambda: self._open_var_numpad(label.rstrip(":"), var, allow_decimal),
            bg="#0f172a",
            fg=self.ACCENT,
            activebackground="#334155",
            activeforeground=self.ACCENT,
            highlightthickness=0,
            relief="flat",
            font=("DejaVu Sans", 12, "bold"),
            pady=6,
        ).grid(row=row, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=4)

    def _build_log_tab(self) -> None:
        top = tk.Frame(self.tab_log, bg=self.BG, padx=8, pady=6)
        top.pack(fill="x")
        tk.Label(
            top,
            text="EVENT & HARDWARE LOG",
            bg=self.BG,
            fg=self.MUTED,
            font=("DejaVu Sans", 10, "bold"),
        ).pack(side="left")
        tk.Button(
            top,
            text="CLEAR",
            command=self._clear_log,
            bg=self.RED,
            fg="#ffffff",
            relief="flat",
            font=("DejaVu Sans", 10, "bold"),
            padx=12,
            pady=6,
        ).pack(side="right", padx=(6, 0))
        tk.Button(
            top,
            text="BOTTOM",
            command=lambda: self.txt_log.see("end"),
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 10, "bold"),
            padx=12,
            pady=6,
        ).pack(side="right", padx=4)
        tk.Button(
            top,
            text="TOP",
            command=lambda: self.txt_log.see("1.0"),
            bg=self.BTN,
            fg=self.FG,
            relief="flat",
            font=("DejaVu Sans", 10, "bold"),
            padx=12,
            pady=6,
        ).pack(side="right", padx=4)

        log_wrap = tk.Frame(self.tab_log, bg=self.BG)
        log_wrap.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        scroll = tk.Scrollbar(log_wrap, width=28, bg=self.CARD, troughcolor=self.BG)
        scroll.pack(side="right", fill="y")

        self.txt_log = tk.Text(
            log_wrap,
            bg="#020617",
            fg="#e2e8f0",
            font=("DejaVu Sans Mono", 10),
            relief="flat",
            state="disabled",
            yscrollcommand=scroll.set,
        )
        self.txt_log.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.txt_log.yview)

    def _refresh_ports(self) -> List[str]:
        ports = list_serial_port_devices()
        if DEFAULT_MOTOR_PORT not in ports:
            ports.insert(0, DEFAULT_MOTOR_PORT)
        return ports

    def _open_port_picker(self) -> None:
        ports = self._refresh_ports()
        TouchPortDialog(
            self,
            current_port=self.var_set_port.get().strip(),
            detected_ports=ports,
            on_select=lambda p: self.var_set_port.set(p),
        )

    def _open_var_numpad(self, title: str, var: tk.StringVar, allow_decimal: bool) -> None:
        TouchNumpadDialog(
            self,
            title=title,
            initial_value=var.get(),
            allow_decimal=allow_decimal,
            on_submit=lambda val: var.set(val),
        )

    @staticmethod
    def _format_pin_hint(pin: object, bounce_s: object) -> str:
        bounce_val = float(bounce_s)  # type: ignore[arg-type]
        if bounce_val <= 0:
            return f"GPIO {pin} | Debounce Off"
        return f"GPIO {pin} | {int(round(bounce_val * 1000))}ms"

    def _set_bounce_ms(self, ms: int) -> None:
        ms = max(0, min(5000, int(ms)))
        self.var_set_bounce_ms.set(f"{ms} ms" if ms > 0 else "0 ms (Off)")
        self.var_set_bounce.set(f"{ms / 1000.0:.3f}")

    def _nudge_bounce_ms(self, delta_ms: int) -> None:
        try:
            cur_ms = int(round(float(self.var_set_bounce.get().strip()) * 1000))
        except ValueError:
            cur_ms = int(round(DEFAULT_BOUNCE_TIME * 1000))
        self._set_bounce_ms(cur_ms + delta_ms)

    def _nudge_pin(self, delta: int) -> None:
        try:
            cur_pin = int(self.var_set_pin.get().strip(), 0)
        except ValueError:
            cur_pin = DEFAULT_SENSOR_PIN
        self.var_set_pin.set(str(max(0, min(27, cur_pin + delta))))

    def _open_debounce_ms_numpad(self) -> None:
        try:
            cur_ms = int(round(float(self.var_set_bounce.get().strip()) * 1000))
        except ValueError:
            cur_ms = int(round(DEFAULT_BOUNCE_TIME * 1000))
        TouchNumpadDialog(
            self,
            title="Debounce Time (ms)",
            initial_value=str(cur_ms),
            allow_decimal=False,
            on_submit=lambda val: self._set_bounce_ms(int(val)),
        )

    def _open_speed_numpad(self) -> None:
        TouchNumpadDialog(
            self,
            title="Set Motor Speed",
            initial_value=str(self.var_speed.get()),
            allow_decimal=False,
            on_submit=lambda val: self.apply_speed(int(float(val))),
        )

    def _open_target_numpad(self) -> None:
        def _apply(val: str) -> None:
            n = max(1, int(float(val)))
            self.var_target_n.set(n)

        TouchNumpadDialog(
            self,
            title="Target Pill Count (N)",
            initial_value=str(self.var_target_n.get()),
            allow_decimal=False,
            on_submit=_apply,
        )

    def _nudge_speed(self, delta: int) -> None:
        new_spd = max(1, min(65535, self.var_speed.get() + delta))
        self.apply_speed(new_spd)

    def _on_speed_slider(self, _value: str) -> None:
        if self._speed_debounce_id is not None:
            self.after_cancel(self._speed_debounce_id)
        self._speed_debounce_id = self.after(120, lambda: self.apply_speed(self.var_speed.get()))

    def _bind_autosave_traces(self) -> None:
        """Auto-save settings immediately whenever any UI setting variable changes."""
        watched_vars: List[tk.Variable] = [
            self.var_target_n,
            self.var_reset_before_dispense,
            self.var_set_port,
            self.var_set_baud,
            self.var_set_motor_id,
            self.var_set_pin,
            self.var_set_pull_up,
            self.var_set_bounce,
            self.var_set_step_angle,
            self.var_set_subdiv,
            self.var_set_speed,
            self.var_set_wait_reply,
            self.var_set_sim,
        ]
        for var in watched_vars:
            var.trace_add("write", self._on_setting_var_changed)

    def _on_setting_var_changed(self, *_args: object) -> None:
        if getattr(self, "_suppress_autosave", False):
            return
        try:
            cfg = self._read_settings_form()
        except Exception:
            return
        self._config = cfg
        self.controller.config = cfg
        self._save_current_config(cfg)

    def _save_current_config(self, cfg: DispenserConfig) -> None:
        if self._config_path is None:
            return
        try:
            save_config(cfg, self._config_path)
        except Exception as exc:
            self._append_log("ERR", f"Failed to save settings: {exc}")

    def apply_speed(self, speed: int) -> None:
        speed = max(1, min(65535, int(speed)))
        self.var_speed.set(speed)
        self.var_set_speed.set(str(speed))
        self.controller.config.speed = speed
        self._save_current_config(self.controller.config)
        self._run_bg(lambda: self.controller.set_speed(speed))

    def _nudge_target(self, delta: int) -> None:
        new_n = max(1, self.var_target_n.get() + delta)
        self.var_target_n.set(new_n)
        self.controller.config.target_pills = new_n

    def on_start_motor(self) -> None:
        self._run_bg(self.controller.start_continuous)

    def on_stop_motor(self) -> None:
        self._run_bg(self.controller.stop)

    def on_reset_count(self) -> None:
        self.controller.reset_count()

    def on_dispense_n(self) -> None:
        target = max(1, int(self.var_target_n.get()))
        reset_total = self.var_reset_before_dispense.get()
        self.controller.config.target_pills = target
        self.controller.config.reset_before_dispense = reset_total
        self._save_current_config(self.controller.config)
        self._run_bg(lambda: self.controller.dispense_n(target, reset_total=reset_total))

    def on_dispense_shortcut(self, amount: int) -> None:
        """One-tap shortcut to immediately dispense 10, 20, or 30 pills."""
        target = max(1, int(amount))
        self.var_target_n.set(target)
        reset_total = self.var_reset_before_dispense.get()
        self.controller.config.target_pills = target
        self.controller.config.reset_before_dispense = reset_total
        self._save_current_config(self.controller.config)
        self._run_bg(lambda: self.controller.dispense_n(target, reset_total=reset_total))

    def _read_settings_form(self) -> DispenserConfig:
        port = self.var_set_port.get().strip() or DEFAULT_MOTOR_PORT
        baud = int(self.var_set_baud.get().strip(), 0)
        motor_id = int(self.var_set_motor_id.get().strip(), 0)
        pin = int(self.var_set_pin.get().strip(), 0)
        bounce = float(self.var_set_bounce.get().strip())
        step_angle = int(self.var_set_step_angle.get().strip(), 0)
        subdiv = int(self.var_set_subdiv.get().strip(), 0)
        speed = int(self.var_set_speed.get().strip(), 0)

        if not 1 <= motor_id <= 247:
            raise ValueError("Motor ID must be in 1..247")
        if not 0 <= pin <= 27:
            raise ValueError("Sensor GPIO pin (BCM) must be in 0..27")
        if bounce < 0:
            raise ValueError("Bounce time must be >= 0")
        if speed < 1:
            raise ValueError("Speed must be >= 1")

        return DispenserConfig(
            motor_port=port,
            baudrate=baud,
            motor_id=motor_id,
            sensor_pin=pin,
            pull_up=self.var_set_pull_up.get(),
            bounce_time=bounce,
            step_angle=step_angle,
            subdivision=subdiv,
            speed=speed,
            wait_reply=self.var_set_wait_reply.get(),
            simulation_mode=self.var_set_sim.get(),
            target_pills=max(1, int(self.var_target_n.get())),
            reset_before_dispense=self.var_reset_before_dispense.get(),
        )

    def on_apply_settings(self) -> None:
        try:
            cfg = self._read_settings_form()
        except Exception as exc:
            messagebox.showerror("Invalid Settings", str(exc), parent=self)
            return
        self._suppress_autosave = True
        try:
            self._config = cfg
            self.controller.config = cfg
            self.var_speed.set(cfg.speed)
            self._set_bounce_ms(int(round(cfg.bounce_time * 1000)))
            self.lbl_pin_hint.configure(
                text=self._format_pin_hint(cfg.sensor_pin, cfg.bounce_time)
            )
        finally:
            self._suppress_autosave = False
        self._save_current_config(cfg)
        if self._config_path is not None:
            self._append_log("INFO", f"Settings saved to {self._config_path.name}")
        self._run_bg(lambda: self.controller.connect(cfg))

    def on_reset_sensor_defaults(self) -> None:
        defaults = DispenserConfig()
        self._suppress_autosave = True
        try:
            self.var_set_pin.set(str(defaults.sensor_pin))
            self.var_set_pull_up.set(defaults.pull_up)
            self._set_bounce_ms(int(round(defaults.bounce_time * 1000)))
        finally:
            self._suppress_autosave = False
        self._on_setting_var_changed()
        self._append_log("INFO", "Sensor pin & debounce reset to defaults and saved.")

    def on_reset_defaults(self) -> None:
        defaults = DispenserConfig()
        self._suppress_autosave = True
        try:
            self.var_set_port.set(defaults.motor_port)
            self.var_set_baud.set(str(defaults.baudrate))
            self.var_set_motor_id.set(str(defaults.motor_id))
            self.var_set_pin.set(str(defaults.sensor_pin))
            self.var_set_pull_up.set(defaults.pull_up)
            self._set_bounce_ms(int(round(defaults.bounce_time * 1000)))
            self.var_set_step_angle.set(str(defaults.step_angle))
            self.var_set_subdiv.set(str(defaults.subdivision))
            self.var_set_speed.set(str(defaults.speed))
            self.var_set_wait_reply.set(defaults.wait_reply)
            self.var_set_sim.set(defaults.simulation_mode)
        finally:
            self._suppress_autosave = False
        self._on_setting_var_changed()
        self._append_log("INFO", "All settings reset to defaults and saved.")

    def on_disconnect(self) -> None:
        self._run_bg(self.controller.disconnect)

    def connect_async(self) -> None:
        self._run_bg(lambda: self.controller.connect(self._config))

    def _run_bg(self, fn: Callable[[], None]) -> None:
        def _worker() -> None:
            try:
                fn()
            except Exception as exc:
                self._ui_queue.put(lambda e=exc: self._handle_bg_error(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _handle_bg_error(self, exc: Exception) -> None:
        self._append_log("ERR", str(exc))
        messagebox.showerror("Operation Error", str(exc), parent=self)

    def _refresh_state_ui(self) -> None:
        snap = self.controller.snapshot()
        self.var_pill_count.set(str(snap["total_pills"]))

        batch = int(snap["batch_pills"])  # type: ignore[arg-type]
        target = int(snap["target_pills"])  # type: ignore[arg-type]
        disp_active = bool(snap["dispense_active"])
        disp_done = bool(snap["dispense_completed"])

        if disp_active:
            self.var_batch_text.set(f"Dispensing: {batch} / {target}")
        elif disp_done:
            self.var_batch_text.set(f"Done: {batch} / {target}")
        else:
            self.var_batch_text.set(f"Batch: {batch} / {target}")

        pct = min(100.0, (batch / max(target, 1)) * 100.0)
        self.progress_bar["value"] = pct

        if snap["simulation_mode"] and snap["motor_connected"]:
            self.var_conn_badge.set(f"SIM MODE | GPIO {snap['sensor_pin']}")
            self.lbl_conn_badge.configure(bg="#b45309")
        elif snap["motor_connected"] and snap["sensor_connected"]:
            self.var_conn_badge.set(f"READY | ID {snap['motor_id']} | GPIO {snap['sensor_pin']}")
            self.lbl_conn_badge.configure(bg=self.GREEN)
        elif snap["motor_connected"] and not snap["sensor_connected"]:
            self.var_conn_badge.set(f"MOTOR OK | GPIO {snap['sensor_pin']} ERR")
            self.lbl_conn_badge.configure(bg=self.AMBER)
        elif not snap["motor_connected"] and snap["sensor_connected"]:
            self.var_conn_badge.set(f"MOTOR ERR ({snap['motor_port']})")
            self.lbl_conn_badge.configure(bg=self.RED)
        else:
            err_hint = str(snap.get("last_error") or "").strip()
            self.var_conn_badge.set("HW ERR (SEE LOG)" if err_hint else "DISCONNECTED")
            self.lbl_conn_badge.configure(bg=self.RED)

        if snap["motor_running"]:
            self.var_motor_badge.set("RUNNING")
            self.lbl_motor_badge.configure(bg=self.GREEN)
        else:
            self.var_motor_badge.set("STOPPED")
            self.lbl_motor_badge.configure(bg="#475569")

        self.lbl_pin_hint.configure(
            text=self._format_pin_hint(snap["sensor_pin"], snap["bounce_time"])
        )

    def _append_log(self, level: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", f"[{ts}] [{level}] {message}\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _clear_log(self) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                cb = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                cb()
            except Exception:
                pass
        self.after(40, self._drain_ui_queue)

    def set_fullscreen(self, enabled: bool) -> None:
        self._fullscreen = enabled
        self.attributes("-fullscreen", enabled)
        self.btn_fullscreen.configure(text="WINDOWED" if enabled else "FULLSCREEN")

    def toggle_fullscreen(self) -> None:
        self.set_fullscreen(not self._fullscreen)

    def _on_close(self) -> None:
        try:
            self._on_setting_var_changed()
            self.controller.disconnect()
        finally:
            self.destroy()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Raspberry Pi Touchscreen UI Test Script for Medicine Pill Dispenser"
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="Path to JSON settings file (default: dispenser_settings.json)",
    )
    parser.add_argument("--port", default=None, help="Motor RS485 serial port")
    parser.add_argument("--baud", type=int, default=None, help="Serial baud rate")
    parser.add_argument("--id", type=int, default=None, help="Motor Modbus slave ID")
    parser.add_argument("--pin", type=int, default=None, help="Sensor GPIO BCM pin")
    parser.add_argument("--bounce", type=float, default=None, help="Sensor debounce time (s)")
    parser.add_argument("--speed", type=int, default=None, help="Default motor speed")
    parser.add_argument("--step-angle", type=int, default=None, help="Step angle")
    parser.add_argument("--subdivision", type=int, default=None, help="Subdivision")
    parser.add_argument("--fullscreen", action="store_true", help="Launch fullscreen for RPi screen")
    parser.add_argument("--geometry", default="800x480", help="Window geometry (default 800x480)")
    parser.add_argument(
        "--sim", action="store_true", default=None, help="Start in Simulation Mode (no hardware)"
    )
    parser.add_argument(
        "--hide-cursor", action="store_true", help="Hide mouse cursor for kiosk touchscreen"
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    cfg_path = Path(args.config)
    cfg = load_config(cfg_path)
    if args.port is not None:
        cfg.motor_port = args.port
    if args.baud is not None:
        cfg.baudrate = args.baud
    if args.id is not None:
        cfg.motor_id = args.id
    if args.pin is not None:
        cfg.sensor_pin = args.pin
    if args.bounce is not None:
        cfg.bounce_time = args.bounce
    if args.speed is not None:
        cfg.speed = args.speed
    if args.step_angle is not None:
        cfg.step_angle = args.step_angle
    if args.subdivision is not None:
        cfg.subdivision = args.subdivision
    if args.sim is not None:
        cfg.simulation_mode = args.sim

    app = RpiDispenserApp(
        initial_config=cfg,
        fullscreen=args.fullscreen,
        geometry=args.geometry,
        auto_connect=True,
        hide_cursor=args.hide_cursor,
        config_path=cfg_path,
    )
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
