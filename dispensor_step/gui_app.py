"""Tkinter GUI for controlling a Kamoer stepper motor over USB-Serial RS485 (Modbus-RTU)."""

from __future__ import annotations

import logging
import queue
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, scrolledtext, ttk
from typing import Callable, Dict, List, Optional

from kamoer_stepper import PROFILES, KamoerStepper, get_profile
from modbus_rtu import (
    ModbusError,
    ModbusExceptionResponse,
    ModbusRTUClient,
    ModbusTimeoutError,
    find_usb_rs485_ports,
    list_serial_ports,
)

BAUD_RATES = ["9600", "19200", "38400", "57600", "115200"]
RAW_FUNCTIONS = [
    ("0x01 Read Coils", 0x01),
    ("0x03 Read Holding Registers", 0x03),
    ("0x04 Read Input Registers", 0x04),
    ("0x05 Write Single Coil", 0x05),
    ("0x06 Write Single Register", 0x06),
    ("0x10 Write Multiple Registers", 0x10),
]


def parse_int_flex(text: str) -> int:
    """Parse a decimal or hexadecimal (0x...) integer string."""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Empty integer field")
    return int(cleaned, 0)


class _TkQueueLogHandler(logging.Handler):
    """Forwards modbus_rtu TX/RX debug logs safely into the GUI queue."""

    def __init__(self, log_fn: Callable[[str, str], None]) -> None:
        super().__init__()
        self._log_fn = log_fn

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if msg.startswith("TX:"):
            self._log_fn("TX", msg)
        elif msg.startswith("RX:"):
            self._log_fn("RX", msg)
        elif record.levelno >= logging.ERROR:
            self._log_fn("ERR", msg)


class KamoerStepperGUI(tk.Tk):
    """Desktop GUI for Kamoer Modbus-RTU stepper motor commissioning and operation."""

    def __init__(self) -> None:
        super().__init__()
        self.title("Kamoer Stepper Motor RS485 Controller")
        self.geometry("1040x760")
        self.minsize(900, 660)

        self.style = ttk.Style(self)
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass
        self._configure_styles()

        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._client: Optional[ModbusRTUClient] = None
        self._io_lock = threading.Lock()
        self._scan_stop = threading.Event()
        self._timed_stop = threading.Event()
        self._poll_stop = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._port_map: Dict[str, str] = {}
        self._slave_id_customized = False

        # Tk variables
        self.var_port = tk.StringVar()
        self.var_baud = tk.StringVar(value="9600")
        self.var_parity = tk.StringVar(value="N")
        self.var_profile = tk.StringVar(value="kamoer_step")
        self.var_slave_id = tk.StringVar(value="1")
        self.var_rts_rs485 = tk.BooleanVar(value=False)
        self.var_wait_reply = tk.BooleanVar(value=True)
        self.var_conn_status = tk.StringVar(value="Disconnected")

        self.var_rpm = tk.StringVar(value="20")
        self.var_dir = tk.StringVar(value="cw")
        self.var_duration = tk.StringVar(value="5.0")
        self.var_revolutions = tk.StringVar(value="1.0")
        self.var_step_angle = tk.StringVar(value="180")
        self.var_subdivision = tk.StringVar(value="32")
        self.var_apply_cfg_on_start = tk.BooleanVar(value=True)
        self.var_auto_poll = tk.BooleanVar(value=False)
        self.var_show_hex = tk.BooleanVar(value=True)

        self.var_raw_fc = tk.StringVar(value=RAW_FUNCTIONS[1][0])
        self.var_raw_addr = tk.StringVar(value="0x0008")
        self.var_raw_count = tk.StringVar(value="2")
        self.var_raw_values = tk.StringVar(value="1")
        self.var_raw_result = tk.StringVar(value="(no command sent yet)")

        self._status_vars: Dict[str, tk.StringVar] = {
            "running": tk.StringVar(value="--"),
            "direction": tk.StringVar(value="--"),
            "actual_rpm": tk.StringVar(value="--"),
            "error_code": tk.StringVar(value="--"),
            "fw_version_raw": tk.StringVar(value="--"),
            "hw_version_raw": tk.StringVar(value="--"),
        }

        self._build_ui()
        self._setup_logging()
        self.refresh_ports()
        self.after(50, self._drain_ui_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind_all("<Control-i>", lambda _e: self.open_change_slave_id_dialog())
        self.bind_all("<Control-I>", lambda _e: self.open_change_slave_id_dialog())
        self._log("INFO", "GUI ready. Select USB-RS485 port and click Connect. (Ctrl+I: Change Slave ID)")

    def _configure_styles(self) -> None:
        self.style.configure("Header.TLabel", font=("Segoe UI", 10, "bold"))
        self.style.configure("StatusOff.TLabel", foreground="#b91c1c", font=("Segoe UI", 10, "bold"))
        self.style.configure("StatusOn.TLabel", foreground="#15803d", font=("Segoe UI", 10, "bold"))
        self.style.configure("Primary.TButton", font=("Segoe UI", 9, "bold"))
        self.style.configure(
            "Estop.TButton",
            font=("Segoe UI", 10, "bold"),
            foreground="#ffffff",
            background="#dc2626",
        )
        self.style.map(
            "Estop.TButton",
            background=[("active", "#b91c1c"), ("pressed", "#991b1b")],
            foreground=[("active", "#ffffff")],
        )

    def _setup_logging(self) -> None:
        modbus_logger = logging.getLogger("modbus_rtu")
        modbus_logger.setLevel(logging.DEBUG)
        handler = _TkQueueLogHandler(self._log)
        modbus_logger.addHandler(handler)
        self._log_handler = handler

    # ---- UI Layout ----

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)
        outer.rowconfigure(2, weight=1)

        self._build_connection_bar(outer)
        self._build_tabs(outer)
        self._build_log_panel(outer)

    def _build_connection_bar(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text="USB-Serial / RS485 Connection", padding=8)
        frame.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="Port:").grid(row=0, column=0, sticky="w", padx=(0, 4))
        self.cmb_port = ttk.Combobox(frame, textvariable=self.var_port, state="readonly", width=36)
        self.cmb_port.grid(row=0, column=1, sticky="ew", padx=(0, 6))

        ttk.Button(frame, text="Refresh", command=self.refresh_ports, width=8).grid(
            row=0, column=2, padx=(0, 10)
        )

        ttk.Label(frame, text="Baud:").grid(row=0, column=3, sticky="w", padx=(0, 4))
        ttk.Combobox(
            frame, textvariable=self.var_baud, values=BAUD_RATES, state="readonly", width=8
        ).grid(row=0, column=4, padx=(0, 10))

        ttk.Label(frame, text="Parity:").grid(row=0, column=5, sticky="w", padx=(0, 4))
        ttk.Combobox(
            frame, textvariable=self.var_parity, values=["N", "E", "O"], state="readonly", width=3
        ).grid(row=0, column=6, padx=(0, 10))

        self.btn_connect = ttk.Button(
            frame, text="Connect", command=self.toggle_connection, style="Primary.TButton", width=12
        )
        self.btn_connect.grid(row=0, column=7, padx=(0, 8))

        self.lbl_conn = ttk.Label(frame, textvariable=self.var_conn_status, style="StatusOff.TLabel")
        self.lbl_conn.grid(row=0, column=8, sticky="w")

        # Row 1: Profile, Slave ID, Bus Scan, Emergency Stop
        row2 = ttk.Frame(frame)
        row2.grid(row=1, column=0, columnspan=9, sticky="ew", pady=(8, 0))

        ttk.Label(row2, text="Profile:").pack(side=tk.LEFT, padx=(0, 4))
        cmb_prof = ttk.Combobox(
            row2,
            textvariable=self.var_profile,
            values=sorted(PROFILES),
            state="readonly",
            width=10,
        )
        cmb_prof.pack(side=tk.LEFT, padx=(0, 12))
        cmb_prof.bind("<<ComboboxSelected>>", self._on_profile_changed)

        ttk.Label(row2, text="Slave ID (dec/0x):").pack(side=tk.LEFT, padx=(0, 4))
        ent_id = ttk.Entry(row2, textvariable=self.var_slave_id, width=7)
        ent_id.pack(side=tk.LEFT, padx=(0, 4))
        ent_id.bind("<KeyRelease>", lambda _e: setattr(self, "_slave_id_customized", True))

        ttk.Button(
            row2,
            text="Change ID...",
            command=self.open_change_slave_id_dialog,
            width=11,
        ).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Checkbutton(row2, text="RTS RS485", variable=self.var_rts_rs485).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Checkbutton(
            row2,
            text="Wait Reply",
            variable=self.var_wait_reply,
            command=self._on_wait_reply_toggled,
        ).pack(side=tk.LEFT, padx=(0, 12))

        self.btn_scan_common = ttk.Button(
            row2, text="Scan (1, 192)", command=lambda: self.start_bus_scan(common_only=True)
        )
        self.btn_scan_common.pack(side=tk.LEFT, padx=(0, 4))

        self.btn_scan_full = ttk.Button(
            row2, text="Scan 1..247", command=lambda: self.start_bus_scan(common_only=False)
        )
        self.btn_scan_full.pack(side=tk.LEFT, padx=(0, 4))

        self.btn_scan_stop = ttk.Button(
            row2, text="Stop Scan", command=self.stop_bus_scan, state=tk.DISABLED
        )
        self.btn_scan_stop.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Button(
            row2, text="EMERGENCY STOP", command=self.emergency_stop, style="Estop.TButton"
        ).pack(side=tk.RIGHT)

    def _build_tabs(self, parent: ttk.Frame) -> None:
        nb = ttk.Notebook(parent)
        nb.grid(row=1, column=0, sticky="nsew", pady=(0, 8))

        tab_ctrl = ttk.Frame(nb, padding=10)
        tab_raw = ttk.Frame(nb, padding=10)
        nb.add(tab_ctrl, text="Motor Control & Telemetry")
        nb.add(tab_raw, text="Raw Modbus Console")

        self._build_control_tab(tab_ctrl)
        self._build_raw_tab(tab_raw)

    def _build_control_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=3)
        parent.columnconfigure(1, weight=2)
        parent.rowconfigure(1, weight=1)

        # Motion Control Card
        motion = ttk.LabelFrame(parent, text="Motion Control", padding=10)
        motion.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 8))

        # Speed + Presets
        spd_row = ttk.Frame(motion)
        spd_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(spd_row, text="Speed (RPM):", width=14).pack(side=tk.LEFT)
        ttk.Entry(spd_row, textvariable=self.var_rpm, width=10).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(spd_row, text="Apply Speed", command=self.apply_speed).pack(
            side=tk.LEFT, padx=(0, 10)
        )
        for preset in (10, 30, 60, 120):
            ttk.Button(
                spd_row,
                text=f"{preset}",
                width=4,
                command=lambda v=preset: self._set_rpm_preset(v),
            ).pack(side=tk.LEFT, padx=2)

        # Direction
        dir_row = ttk.Frame(motion)
        dir_row.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(dir_row, text="Direction:", width=14).pack(side=tk.LEFT)
        ttk.Radiobutton(
            dir_row, text="CW (Forward)", variable=self.var_dir, value="cw"
        ).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Radiobutton(
            dir_row, text="CCW (Reverse)", variable=self.var_dir, value="ccw"
        ).pack(side=tk.LEFT)

        # Continuous Run
        cont_row = ttk.Frame(motion)
        cont_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(cont_row, text="Continuous:", width=14).pack(side=tk.LEFT)
        ttk.Button(
            cont_row,
            text="Start Continuous",
            command=self.start_continuous,
            style="Primary.TButton",
            width=18,
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(cont_row, text="Stop Motor", command=self.stop_motor, width=14).pack(
            side=tk.LEFT
        )

        # Timed Run
        timed_row = ttk.Frame(motion)
        timed_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(timed_row, text="Timed Run (s):", width=14).pack(side=tk.LEFT)
        ttk.Entry(timed_row, textvariable=self.var_duration, width=10).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(timed_row, text="Run Timed", command=self.run_timed, width=14).pack(
            side=tk.LEFT
        )

        # Revolutions Move
        rev_row = ttk.Frame(motion)
        rev_row.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(rev_row, text="Revolutions:", width=14).pack(side=tk.LEFT)
        ttk.Entry(rev_row, textvariable=self.var_revolutions, width=10).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(
            rev_row, text="Move Revolutions", command=self.move_revolutions, width=18
        ).pack(side=tk.LEFT)

        ttk.Separator(motion, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # Device Configuration Actions
        cfg_row = ttk.Frame(motion)
        cfg_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(cfg_row, text="Step Angle (0.01°):").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(cfg_row, textvariable=self.var_step_angle, width=6).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(cfg_row, text="Apply", command=self.apply_step_angle, width=6).pack(
            side=tk.LEFT, padx=(0, 10)
        )

        ttk.Label(cfg_row, text="Subdivision:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Combobox(
            cfg_row,
            textvariable=self.var_subdivision,
            values=["1", "2", "4", "8", "16", "32", "64", "128", "256"],
            width=5,
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(cfg_row, text="Apply", command=self.apply_subdivision, width=6).pack(
            side=tk.LEFT, padx=(0, 10)
        )

        cfg_row2 = ttk.Frame(motion)
        cfg_row2.pack(fill=tk.X)
        ttk.Checkbutton(
            cfg_row2,
            text="Apply Angle & Subdiv on Start",
            variable=self.var_apply_cfg_on_start,
        ).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Button(cfg_row2, text="Enable Remote (0x1004)", command=self.enable_remote).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(cfg_row2, text="Save to Flash", command=self.save_to_flash).pack(side=tk.LEFT)

        # Right Column: Telemetry + Discovered Slaves
        telem = ttk.LabelFrame(parent, text="Status & Telemetry", padding=10)
        telem.grid(row=0, column=1, sticky="nsew", pady=(0, 8))
        telem.columnconfigure(1, weight=1)

        btn_bar = ttk.Frame(telem)
        btn_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Button(btn_bar, text="Read Status", command=self.read_status_once).pack(
            side=tk.LEFT, padx=(0, 10)
        )
        ttk.Checkbutton(
            btn_bar,
            text="Auto-Poll (1s)",
            variable=self.var_auto_poll,
            command=self.toggle_auto_poll,
        ).pack(side=tk.LEFT)

        fields = [
            ("Running", "running"),
            ("Direction", "direction"),
            ("Actual RPM", "actual_rpm"),
            ("Error Code", "error_code"),
            ("FW Version (raw)", "fw_version_raw"),
            ("HW Version (raw)", "hw_version_raw"),
        ]
        for idx, (label, key) in enumerate(fields, start=1):
            ttk.Label(telem, text=f"{label}:").grid(row=idx, column=0, sticky="w", pady=2)
            ttk.Label(telem, textvariable=self._status_vars[key], font=("Consolas", 10)).grid(
                row=idx, column=1, sticky="w", padx=(8, 0), pady=2
            )

        # Discovered Slaves Box
        scan_box = ttk.LabelFrame(parent, text="Discovered Modbus Slaves (Double-click to select)", padding=8)
        scan_box.grid(row=1, column=1, sticky="nsew")
        scan_box.rowconfigure(0, weight=1)
        scan_box.columnconfigure(0, weight=1)

        self.lst_slaves = tk.Listbox(scan_box, height=5, font=("Consolas", 10))
        self.lst_slaves.grid(row=0, column=0, sticky="nsew")
        self.lst_slaves.bind("<Double-Button-1>", self._on_slave_selected)

    def _build_raw_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)

        ttk.Label(parent, text="Function Code:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(
            parent,
            textvariable=self.var_raw_fc,
            values=[label for label, _ in RAW_FUNCTIONS],
            state="readonly",
            width=30,
        ).grid(row=0, column=1, sticky="w", pady=4, padx=(6, 0))

        ttk.Label(parent, text="Address (dec/0x):").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(parent, textvariable=self.var_raw_addr, width=16).grid(
            row=1, column=1, sticky="w", pady=4, padx=(6, 0)
        )

        ttk.Label(parent, text="Read Count (FC 01/03/04):").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(parent, textvariable=self.var_raw_count, width=16).grid(
            row=2, column=1, sticky="w", pady=4, padx=(6, 0)
        )

        ttk.Label(parent, text="Write Value(s) (FC 05/06/10):").grid(
            row=3, column=0, sticky="w", pady=4
        )
        ttk.Entry(parent, textvariable=self.var_raw_values, width=36).grid(
            row=3, column=1, sticky="w", pady=4, padx=(6, 0)
        )

        ttk.Button(
            parent, text="Send Raw Modbus Frame", command=self.send_raw_command, style="Primary.TButton"
        ).grid(row=4, column=1, sticky="w", pady=8, padx=(6, 0))

        ttk.Label(parent, text="Response:").grid(row=5, column=0, sticky="nw", pady=4)
        ttk.Label(
            parent,
            textvariable=self.var_raw_result,
            font=("Consolas", 10),
            wraplength=700,
            justify=tk.LEFT,
        ).grid(row=5, column=1, sticky="w", pady=4, padx=(6, 0))

    def _build_log_panel(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text="RS485 / Modbus Activity Log", padding=6)
        frame.grid(row=2, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(frame)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Checkbutton(
            toolbar, text="Show Raw TX/RX Hex Frames", variable=self.var_show_hex
        ).pack(side=tk.LEFT)
        ttk.Button(toolbar, text="Clear Log", command=self.clear_log, width=10).pack(side=tk.RIGHT)

        self.txt_log = scrolledtext.ScrolledText(
            frame,
            height=10,
            font=("Consolas", 9),
            bg="#0f172a",
            fg="#e2e8f0",
            insertbackground="#e2e8f0",
            state=tk.DISABLED,
        )
        self.txt_log.grid(row=1, column=0, sticky="nsew")
        self.txt_log.tag_configure("TX", foreground="#38bdf8")
        self.txt_log.tag_configure("RX", foreground="#facc15")
        self.txt_log.tag_configure("OK", foreground="#4ade80")
        self.txt_log.tag_configure("WARN", foreground="#fb923c")
        self.txt_log.tag_configure("ERR", foreground="#f87171")
        self.txt_log.tag_configure("INFO", foreground="#cbd5e1")

    # ---- Queue & Logging ----

    def _log(self, level: str, message: str) -> None:
        if level in ("TX", "RX") and not self.var_show_hex.get():
            return
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self._ui_queue.put(lambda: self._append_log_line(ts, level, message))

    def _append_log_line(self, ts: str, level: str, message: str) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.insert(tk.END, f"[{ts}] [{level:<4}] {message}\n", level)
        self.txt_log.see(tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def clear_log(self) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.delete("1.0", tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as exc:
                print(f"UI callback error: {exc}")
        self.after(50, self._drain_ui_queue)

    # ---- Port & Connection Management ----

    def refresh_ports(self) -> None:
        usb_devices = {p.device for p in find_usb_rs485_ports()}
        ports = list_serial_ports()
        self._port_map.clear()
        labels: List[str] = []
        preferred_label: Optional[str] = None

        for p in ports:
            tag = " [USB-RS485]" if p.device in usb_devices else ""
            label = f"{p.device} - {p.description}{tag}"
            self._port_map[label] = p.device
            labels.append(label)
            if p.device in usb_devices and preferred_label is None:
                preferred_label = label

        self.cmb_port["values"] = labels
        if preferred_label:
            self.var_port.set(preferred_label)
        elif labels and self.var_port.get() not in self._port_map:
            self.var_port.set(labels[0])
        elif not labels:
            self.var_port.set("")

    def _on_profile_changed(self, _event=None) -> None:
        if not self._slave_id_customized:
            prof = get_profile(self.var_profile.get())
            self.var_slave_id.set(
                f"0x{prof.default_slave_id:02X}" if prof.default_slave_id >= 16 else str(prof.default_slave_id)
            )

    def toggle_connection(self) -> None:
        if self._client is not None:
            self.disconnect()
        else:
            self.connect()

    def connect(self) -> None:
        port_label = self.var_port.get()
        device = self._port_map.get(port_label, port_label.strip())
        if not device:
            messagebox.showwarning("No Port", "Select a serial port (or plug in your USB-RS485 module).")
            return
        try:
            baud = int(self.var_baud.get())
            client = ModbusRTUClient(
                port=device,
                baudrate=baud,
                parity=self.var_parity.get(),
                rs485_rts_mode=self.var_rts_rs485.get(),
                wait_response=self.var_wait_reply.get(),
            )
        except Exception as exc:
            self._log("ERR", f"Failed to open {device}: {exc}")
            messagebox.showerror("Connection Error", f"Could not open {device}:\n{exc}")
            return

        self._client = client
        self.btn_connect.configure(text="Disconnect")
        self.var_conn_status.set(f"Connected ({device} @ {baud})")
        self.lbl_conn.configure(style="StatusOn.TLabel")
        self._log("OK", f"Connected to {device} at {baud} baud ({self.var_parity.get()}81).")

    def disconnect(self) -> None:
        self._scan_stop.set()
        self._timed_stop.set()
        self._poll_stop.set()
        self.var_auto_poll.set(False)

        with self._io_lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None

        self.btn_connect.configure(text="Connect")
        self.var_conn_status.set("Disconnected")
        self.lbl_conn.configure(style="StatusOff.TLabel")
        self._log("INFO", "Serial port closed.")

    def _require_motor(self) -> Optional[KamoerStepper]:
        if self._client is None:
            messagebox.showwarning("Not Connected", "Connect to a USB-RS485 port first.")
            return None
        try:
            slave_id = parse_int_flex(self.var_slave_id.get())
        except ValueError:
            messagebox.showerror("Invalid Slave ID", f"Invalid slave ID: {self.var_slave_id.get()}")
            return None
        return KamoerStepper(
            self._client, slave_id=slave_id, profile=self.var_profile.get()
        )

    def _run_bg(self, label: str, fn: Callable[[], None]) -> None:
        def worker() -> None:
            try:
                fn()
            except ModbusError as exc:
                self._log("ERR", f"{label}: {exc}")
            except Exception as exc:
                self._log("ERR", f"{label} error: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    # ---- Motion & Config Commands ----

    def _set_rpm_preset(self, rpm: float) -> None:
        self.var_rpm.set(f"{rpm:.1f}")
        if self._client is not None:
            self.apply_speed()

    def apply_speed(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return
        try:
            rpm = float(self.var_rpm.get())
        except ValueError:
            messagebox.showerror("Invalid Speed", "Enter a numeric RPM value.")
            return

        def task() -> None:
            with self._io_lock:
                motor.set_speed(rpm)
            self._log("OK", f"Speed set to {rpm:.2f} RPM (slave {motor.slave_id}).")

        self._run_bg("Set Speed", task)

    def _on_wait_reply_toggled(self) -> None:
        if self._client is not None:
            self._client.wait_response = self.var_wait_reply.get()
            self._log(
                "INFO",
                f"Wait for Modbus reply = {self._client.wait_response}",
            )

    def _read_optional_config(self) -> tuple[Optional[int], Optional[int]]:
        if not self.var_apply_cfg_on_start.get():
            return None, None
        step_angle = int(self.var_step_angle.get())
        subdivision = int(self.var_subdivision.get())
        return step_angle, subdivision

    def start_continuous(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return
        try:
            rpm = float(self.var_rpm.get())
            step_angle, subdivision = self._read_optional_config()
        except ValueError:
            messagebox.showerror(
                "Invalid Input", "Enter numeric Speed, Step Angle, and Subdivision values."
            )
            return
        cw = self.var_dir.get() == "cw"

        def task() -> None:
            with self._io_lock:
                motor.run(
                    rpm=rpm,
                    cw=cw,
                    step_angle=step_angle,
                    subdivision=subdivision,
                )
            self._log(
                "OK",
                f"Started continuous run: speed={rpm:.2f}, {'CW' if cw else 'CCW'} "
                f"(profile={motor.profile.name}, slave={motor.slave_id}).",
            )

        self._run_bg("Start Continuous", task)

    def stop_motor(self) -> None:
        self._timed_stop.set()
        motor = self._require_motor()
        if motor is None:
            return

        def task() -> None:
            with self._io_lock:
                motor.stop()
            self._log("OK", f"Stop command sent to slave {motor.slave_id}.")

        self._run_bg("Stop Motor", task)

    def emergency_stop(self) -> None:
        self._timed_stop.set()
        self._scan_stop.set()
        if self._client is None:
            self._log("WARN", "Emergency Stop clicked while disconnected.")
            return
        motor = self._require_motor()
        if motor is None:
            return

        def task() -> None:
            with self._io_lock:
                motor.stop()
            self._log("WARN", f"EMERGENCY STOP sent to slave {motor.slave_id}.")

        self._run_bg("Emergency Stop", task)

    def run_timed(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return
        try:
            rpm = float(self.var_rpm.get())
            duration_s = float(self.var_duration.get())
            step_angle, subdivision = self._read_optional_config()
            if duration_s <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Invalid Input", "Enter valid numeric Speed, Step Angle, Subdivision, and positive duration (s)."
            )
            return
        cw = self.var_dir.get() == "cw"
        self._timed_stop.clear()

        def task() -> None:
            with self._io_lock:
                motor.run(
                    rpm=rpm,
                    cw=cw,
                    step_angle=step_angle,
                    subdivision=subdivision,
                )
            self._log("OK", f"Timed run started: speed={rpm:.2f} {'CW' if cw else 'CCW'} for {duration_s:.2f}s.")
            deadline = time.monotonic() + duration_s
            while time.monotonic() < deadline and not self._timed_stop.is_set():
                time.sleep(0.05)
            with self._io_lock:
                if self._client is not None:
                    motor.stop()
            reason = "cancelled" if self._timed_stop.is_set() else "completed"
            self._log("OK", f"Timed run {reason}; motor stopped.")

        self._run_bg("Timed Run", task)

    def move_revolutions(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return
        try:
            rpm = float(self.var_rpm.get())
            revs = float(self.var_revolutions.get())
            if rpm <= 0 or revs <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid Input", "Enter positive numeric RPM and revolutions.")
            return
        cw = self.var_dir.get() == "cw"

        def task() -> None:
            with self._io_lock:
                motor.move_revolutions(rpm=rpm, revolutions=revs, cw=cw)
            self._log("OK", f"Move {revs} rev(s) @ {rpm:.2f} RPM {'CW' if cw else 'CCW'} triggered.")

        self._run_bg("Move Revolutions", task)

    def apply_step_angle(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return
        try:
            angle = int(self.var_step_angle.get())
        except ValueError:
            messagebox.showerror("Invalid Step Angle", "Step angle must be an integer (e.g. 180 for 1.80°).")
            return

        def task() -> None:
            with self._io_lock:
                motor.set_step_angle(angle)
            self._log("OK", f"Step angle set to {angle} (0.01° units).")

        self._run_bg("Set Step Angle", task)

    def apply_subdivision(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return
        try:
            microsteps = int(self.var_subdivision.get())
        except ValueError:
            messagebox.showerror("Invalid Subdivision", "Microsteps must be an integer (1..256).")
            return

        def task() -> None:
            with self._io_lock:
                motor.set_subdivision(microsteps)
            self._log("OK", f"Subdivision set to {microsteps} microsteps.")

        self._run_bg("Set Subdivision", task)

    def enable_remote(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return

        def task() -> None:
            with self._io_lock:
                if motor.profile.coil_remote_enable is not None:
                    motor.enable_remote(True)
                    addr = motor.profile.coil_remote_enable
                else:
                    addr = 0x1004
                    motor.client.write_single_coil(motor.slave_id, addr, True)
            self._log("OK", f"RS485 remote enable coil 0x{addr:04X} set ON.")

        self._run_bg("Enable Remote", task)

    def save_to_flash(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return

        def task() -> None:
            with self._io_lock:
                motor.save_to_flash()
            self._log("OK", "Saved current RAM parameters to flash.")

        self._run_bg("Save to Flash", task)

    # ---- Telemetry & Bus Scan ----

    def read_status_once(self) -> None:
        motor = self._require_motor()
        if motor is None:
            return

        def task() -> None:
            with self._io_lock:
                status = motor.read_status()
            self._ui_queue.put(lambda: self._apply_status_to_ui(status))

        self._run_bg("Read Status", task)

    def _apply_status_to_ui(self, status: Dict[str, object]) -> None:
        for key, var in self._status_vars.items():
            if key in status:
                val = status[key]
                var.set(f"{val:.2f}" if isinstance(val, float) else str(val))
            elif f"{key}_error" in status:
                var.set("N/A")
            else:
                var.set("--")

    def toggle_auto_poll(self) -> None:
        if not self.var_auto_poll.get():
            self._poll_stop.set()
            return
        if self._client is None:
            self.var_auto_poll.set(False)
            messagebox.showwarning("Not Connected", "Connect to a USB-RS485 port first.")
            return

        self._poll_stop.clear()

        def poll_loop() -> None:
            while not self._poll_stop.is_set() and self._client is not None:
                motor = self._require_motor()
                if motor is None:
                    break
                try:
                    with self._io_lock:
                        status = motor.read_status()
                    self._ui_queue.put(lambda s=status: self._apply_status_to_ui(s))
                except Exception as exc:
                    self._log("WARN", f"Poll error: {exc}")
                self._poll_stop.wait(1.0)

        self._poll_thread = threading.Thread(target=poll_loop, daemon=True)
        self._poll_thread.start()

    def start_bus_scan(self, common_only: bool) -> None:
        if self._client is None:
            messagebox.showwarning("Not Connected", "Connect to a USB-RS485 port first.")
            return

        candidates = [1, 0xC0] if common_only else list(range(1, 248))
        self._scan_stop.clear()
        self.lst_slaves.delete(0, tk.END)
        self.btn_scan_common.configure(state=tk.DISABLED)
        self.btn_scan_full.configure(state=tk.DISABLED)
        self.btn_scan_stop.configure(state=tk.NORMAL)

        def scan_worker() -> None:
            found: List[int] = []
            try:
                self._log("INFO", f"Scanning {len(candidates)} Modbus ID(s)...")
                for sid in candidates:
                    if self._scan_stop.is_set() or self._client is None:
                        break
                    try:
                        with self._io_lock:
                            self._client.read_holding_registers(sid, 0x0000, 1)
                        hit = True
                    except ModbusExceptionResponse:
                        hit = True
                    except ModbusTimeoutError:
                        hit = False
                    except ModbusError:
                        hit = False

                    if hit:
                        found.append(sid)
                        label = f"ID {sid} (0x{sid:02X})"
                        self._ui_queue.put(lambda txt=label: self.lst_slaves.insert(tk.END, txt))
                        self._log("OK", f"Found Modbus slave at {label}")

                self._log("INFO", f"Bus scan finished. Found {len(found)} device(s).")
            finally:
                self._ui_queue.put(self._reset_scan_buttons)

        threading.Thread(target=scan_worker, daemon=True).start()

    def stop_bus_scan(self) -> None:
        self._scan_stop.set()

    def _reset_scan_buttons(self) -> None:
        self.btn_scan_common.configure(state=tk.NORMAL)
        self.btn_scan_full.configure(state=tk.NORMAL)
        self.btn_scan_stop.configure(state=tk.DISABLED)

    def _on_slave_selected(self, _event=None) -> None:
        sel = self.lst_slaves.curselection()
        if not sel:
            return
        text = self.lst_slaves.get(sel[0])
        # Format: "ID 192 (0xC0)"
        parts = text.split()
        if len(parts) >= 2 and parts[1].isdigit():
            self._slave_id_customized = True
            self.var_slave_id.set(parts[1])
            self._log("INFO", f"Selected Slave ID {parts[1]}")

    # ---- Change Slave ID Shortcut Dialog ----

    def set_gui_slave_id(self, new_id: int) -> None:
        """Update the target Slave ID field in the GUI."""
        self._slave_id_customized = True
        self.var_slave_id.set(str(new_id))
        self._log("INFO", f"Active target Slave ID switched to {new_id} (0x{new_id:02X}).")

    def open_change_slave_id_dialog(self) -> None:
        """Open shortcut dialog (Ctrl+I) to switch or reprogram the motor's Modbus Slave ID."""
        dlg = tk.Toplevel(self)
        dlg.title("Change Modbus Slave ID (Ctrl+I)")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(False, False)

        prof = get_profile(self.var_profile.get())
        default_reg = f"0x{prof.reg_slave_id:04X}" if prof.reg_slave_id is not None else "0x4001"

        var_curr = tk.StringVar(value=self.var_slave_id.get())
        var_new = tk.StringVar(value="2")
        var_reg = tk.StringVar(value=default_reg)
        var_save = tk.BooleanVar(value=prof.coil_flash_save is not None)
        var_info = tk.StringVar(
            value="Tip: Power only ONE motor on the RS485 bus. Click 'Find ID Reg' if unsure of register."
        )

        body = ttk.Frame(dlg, padding=12)
        body.pack(fill=tk.BOTH, expand=True)

        ttk.Label(body, text="Current Slave ID (dec/0x):").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=var_curr, width=12).grid(row=0, column=1, sticky="w", pady=4, padx=(6, 0))

        ttk.Label(body, text="New Slave ID (1..247):").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=var_new, width=12).grid(row=1, column=1, sticky="w", pady=4, padx=(6, 0))

        quick_row = ttk.Frame(body)
        quick_row.grid(row=2, column=0, columnspan=4, sticky="w", pady=(2, 6))
        ttk.Label(quick_row, text="Quick New ID:").pack(side=tk.LEFT, padx=(0, 6))
        for qid in (1, 2, 3, 4, 5, 6, 7, 8, 192):
            lbl = "0xC0" if qid == 192 else str(qid)
            ttk.Button(
                quick_row,
                text=lbl,
                width=4,
                command=lambda v=qid: var_new.set(str(v)),
            ).pack(side=tk.LEFT, padx=1)

        ttk.Label(body, text="Address Register (dec/0x):").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=var_reg, width=12).grid(row=3, column=1, sticky="w", pady=4, padx=(6, 0))

        lbl_info = ttk.Label(body, textvariable=var_info, wraplength=460, foreground="#334155")

        def set_dlg_status(text: str, color: str = "#334155") -> None:
            def _apply() -> None:
                if dlg.winfo_exists():
                    var_info.set(text)
                    lbl_info.configure(foreground=color)

            self._ui_queue.put(_apply)

        def do_read_reg() -> None:
            if self._client is None:
                messagebox.showwarning("Not Connected", "Connect to a USB-RS485 port first.", parent=dlg)
                return
            try:
                cid = parse_int_flex(var_curr.get())
                reg = parse_int_flex(var_reg.get())
            except ValueError as exc:
                messagebox.showerror("Invalid Input", str(exc), parent=dlg)
                return

            def worker() -> None:
                assert self._client is not None
                try:
                    with self._io_lock:
                        val = self._client.read_holding_registers(cid, reg, 1)[0]
                    msg = f"Read reg 0x{reg:04X} from slave {cid}: {val} (0x{val:04X})"
                    set_dlg_status(msg, "#15803d")
                    self._log("OK", msg)
                except Exception as exc:
                    set_dlg_status(f"Read error: {exc}", "#b91c1c")
                    self._log("ERR", f"Read Slave ID Reg: {exc}")

            threading.Thread(target=worker, daemon=True).start()

        def do_find_reg() -> None:
            if self._client is None:
                messagebox.showwarning("Not Connected", "Connect to a USB-RS485 port first.", parent=dlg)
                return
            try:
                cid = parse_int_flex(var_curr.get())
            except ValueError as exc:
                messagebox.showerror("Invalid Input", str(exc), parent=dlg)
                return

            set_dlg_status(f"Probing holding registers on slave {cid}...", "#334155")

            def worker() -> None:
                assert self._client is not None
                matches: List[int] = []
                readable: List[str] = []
                probe_addrs = list(range(0x0000, 0x0020)) + [0x4001]
                try:
                    for addr in probe_addrs:
                        with self._io_lock:
                            try:
                                val = self._client.read_holding_registers(cid, addr, 1)[0]
                            except ModbusExceptionResponse:
                                continue
                            except ModbusTimeoutError:
                                continue
                        readable.append(f"0x{addr:04X}={val}")
                        if val == cid:
                            matches.append(addr)

                    if readable:
                        self._log("INFO", f"Slave {cid} readable regs: {', '.join(readable)}")
                    if matches:
                        best = next((a for a in matches if a not in (0x0000, 0x0001, 0x0008)), matches[0])
                        self._ui_queue.put(lambda: dlg.winfo_exists() and var_reg.set(f"0x{best:04X}"))
                        match_str = ", ".join(f"0x{a:04X}" for a in matches)
                        set_dlg_status(f"Matched Current ID ({cid}) at: {match_str} (selected 0x{best:04X})", "#15803d")
                    elif readable:
                        set_dlg_status(
                            f"No reg == {cid}. Readable regs logged ({len(readable)} found).", "#b45309"
                        )
                    else:
                        set_dlg_status(f"No readable holding registers responded for slave {cid}.", "#b91c1c")
                except Exception as exc:
                    set_dlg_status(f"Probe failed: {exc}", "#b91c1c")
                    self._log("ERR", f"Find ID Reg failed: {exc}")

            threading.Thread(target=worker, daemon=True).start()

        ttk.Button(body, text="Read Reg", command=do_read_reg, width=9).grid(
            row=3, column=2, sticky="w", pady=4, padx=(6, 0)
        )
        ttk.Button(body, text="Find ID Reg", command=do_find_reg, width=11).grid(
            row=3, column=3, sticky="w", pady=4, padx=(4, 0)
        )

        ttk.Checkbutton(
            body,
            text="Save to Flash (if profile supports it)",
            variable=var_save,
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(4, 6))

        lbl_info.grid(row=5, column=0, columnspan=4, sticky="w", pady=(2, 8))

        btn_row = ttk.Frame(body)
        btn_row.grid(row=6, column=0, columnspan=4, sticky="ew")

        def do_write_id() -> None:
            if self._client is None:
                messagebox.showwarning("Not Connected", "Connect to a USB-RS485 port first.", parent=dlg)
                return
            try:
                old_id = parse_int_flex(var_curr.get())
                new_id = parse_int_flex(var_new.get())
                reg = parse_int_flex(var_reg.get())
                if not 1 <= new_id <= 247:
                    raise ValueError("New Slave ID must be in 1..247")
            except ValueError as exc:
                messagebox.showerror("Invalid Input", str(exc), parent=dlg)
                return

            motor = KamoerStepper(self._client, slave_id=old_id, profile=self.var_profile.get())
            save_flash = var_save.get()
            set_dlg_status(f"Writing slave ID {new_id} to reg 0x{reg:04X}...", "#334155")

            def worker() -> None:
                try:
                    with self._io_lock:
                        motor.change_slave_id(
                            new_slave_id=new_id,
                            register_addr=reg,
                            save_to_flash=save_flash,
                        )
                    self._ui_queue.put(lambda: self.set_gui_slave_id(new_id))
                    self._ui_queue.put(lambda: dlg.winfo_exists() and var_curr.set(str(new_id)))
                    set_dlg_status(
                        f"Success: Slave ID changed {old_id} -> {new_id} (reg 0x{reg:04X}).",
                        "#15803d",
                    )
                    self._log(
                        "OK",
                        f"Reprogrammed motor slave ID {old_id} -> {new_id} (reg 0x{reg:04X}).",
                    )
                except Exception as exc:
                    set_dlg_status(f"Change ID error: {exc}", "#b91c1c")
                    self._log("ERR", f"Change Slave ID: {exc}")

            threading.Thread(target=worker, daemon=True).start()

        def do_switch_gui_only() -> None:
            try:
                new_id = parse_int_flex(var_new.get())
                if not 1 <= new_id <= 247:
                    raise ValueError("Slave ID must be in 1..247")
            except ValueError as exc:
                messagebox.showerror("Invalid Input", str(exc), parent=dlg)
                return
            self.set_gui_slave_id(new_id)
            dlg.destroy()

        ttk.Button(
            btn_row, text="Write New ID to Motor", command=do_write_id, style="Primary.TButton"
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="Switch GUI ID Only", command=do_switch_gui_only).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(btn_row, text="Close", command=dlg.destroy).pack(side=tk.RIGHT)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    # ---- Raw Modbus Console ----

    def send_raw_command(self) -> None:
        if self._client is None:
            messagebox.showwarning("Not Connected", "Connect to a USB-RS485 port first.")
            return
        try:
            slave_id = parse_int_flex(self.var_slave_id.get())
            addr = parse_int_flex(self.var_raw_addr.get())
            count = parse_int_flex(self.var_raw_count.get())
            fc_label = self.var_raw_fc.get()
            fc = next(code for lbl, code in RAW_FUNCTIONS if lbl == fc_label)
            raw_vals = [
                parse_int_flex(tok)
                for tok in self.var_raw_values.get().replace(",", " ").split()
                if tok.strip()
            ]
        except Exception as exc:
            messagebox.showerror("Invalid Raw Input", str(exc))
            return

        def task() -> None:
            assert self._client is not None
            with self._io_lock:
                if fc == 0x01:
                    bits = self._client.read_coils(slave_id, addr, count)
                    res = f"Coils @ 0x{addr:04X}: {bits}"
                elif fc == 0x03:
                    regs = self._client.read_holding_registers(slave_id, addr, count)
                    res = "Holding: " + ", ".join(f"{r} (0x{r:04X})" for r in regs)
                elif fc == 0x04:
                    regs = self._client.read_input_registers(slave_id, addr, count)
                    res = "Input: " + ", ".join(f"{r} (0x{r:04X})" for r in regs)
                elif fc == 0x05:
                    if not raw_vals:
                        raise ValueError("Provide 0 or 1 in Write Value(s) for FC 0x05")
                    state = bool(raw_vals[0])
                    self._client.write_single_coil(slave_id, addr, state)
                    res = f"Wrote coil 0x{addr:04X} = {state}"
                elif fc == 0x06:
                    if not raw_vals:
                        raise ValueError("Provide a register value for FC 0x06")
                    self._client.write_single_register(slave_id, addr, raw_vals[0])
                    res = f"Wrote reg 0x{addr:04X} = {raw_vals[0]} (0x{raw_vals[0]:04X})"
                elif fc == 0x10:
                    if not raw_vals:
                        raise ValueError("Provide one or more register values for FC 0x10")
                    self._client.write_multiple_registers(slave_id, addr, raw_vals)
                    res = f"Wrote {len(raw_vals)} reg(s) @ 0x{addr:04X}: {raw_vals}"
                else:
                    raise ValueError(f"Unsupported FC 0x{fc:02X}")

            self._ui_queue.put(lambda: self.var_raw_result.set(res))
            self._log("OK", res)

        self._run_bg("Raw Modbus", task)

    def _on_close(self) -> None:
        logging.getLogger("modbus_rtu").removeHandler(self._log_handler)
        self.disconnect()
        self.destroy()


def main() -> int:
    app = KamoerStepperGUI()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
