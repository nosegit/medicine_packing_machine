"""
Medicine Packing Machine - Conveyor + Dispenser Control UI

PC application connecting to:
  1. Arduino Mega 2560 over USB Serial @ 115200 (station_test_4_conveyor_dispenser firmware)
     -> controls conveyor motor, home sensor, station sensors.
  2. ESP32-C3 dispenser boards over USB-RS485 @ 9600 (dispenserUnit_V7_5)
     -> PING / DISPENSE / STATUS / RESET.

Tabs:
  - Main:
      * Ping all dispenser boards; only responding board buttons are clickable.
      * Click responded boards to add them to the sequence and set pill quantity.
      * Choose final destination: full loop (default 16 carriers, adjustable)
        or smart station (Station 1-4 uses configurable sensor trigger count
        from HOME, default 2/3/4/5) to visit.
      * Click START:
          1) Open selected servo if enabled.
          2) Move conveyor to HOME.
          3) Dispense from dispenser 1, poll until done, wait pill drop delay.
          4) Move conveyor to next HOME, dispense from dispenser 2.
          5) Repeat for all selected dispensers.
          6) Final move: full loop OR smart station MOVE N.
  - Control:
      * Individually control the conveyor (HOME, MOVE n, STATION k, speed, STOP,
        read STATUS), each servo (angle 0-180), and one dispenser board at a
        time (ping, dispense, read status, reset motor, LED).
  - Parameters: tunable firmware and PC timing settings.
"""

import os
import queue
import sys
import threading
import time
import json
from datetime import datetime
from typing import Dict, List, Optional

import tkinter as tk
from tkinter import messagebox, ttk

# Ensure sibling modules are importable regardless of working directory
SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from conveyor_protocol import ConveyorController
from dispenser_protocol import RS485BusController
from sequence_controller import DispenseJob, run_sequence

try:
    import colorama
    from colorama import Fore, Style
    colorama.init(autoreset=True)
    HAS_COLOR = True
except ImportError:
    HAS_COLOR = False

COLOR_MAP = {
    "TX": Fore.CYAN if HAS_COLOR else "",
    "RX": Fore.YELLOW if HAS_COLOR else "",
    "PASS": Fore.GREEN if HAS_COLOR else "",
    "FAIL": Fore.RED if HAS_COLOR else "",
    "ERROR": Fore.RED if HAS_COLOR else "",
    "WARN": Fore.LIGHTYELLOW_EX if HAS_COLOR else "",
    "RETRY": Fore.MAGENTA if HAS_COLOR else "",
    "INFO": Fore.WHITE if HAS_COLOR else "",
}


class MachineControlGUI(tk.Tk):
    PARAM_DEFAULTS = {
        # Arduino Mega firmware parameters
        "speed_pwm": 255,
        "full_rotation_carriers": 16,
        "accel": 10,
        "decel": 15,
        "fast_decel": 35,
        "ramp_ms": 10,
        "edge_debounce_ms": 300,
        "sensor_timeout_ms": 20000,
        "long_press_ms": 1000,
        "servo_idle_deg": 0,
        "servo_toggle_deg": 90,
        # Per-servo open/close angles used manually and by the sequence
        "servo1_open_deg": 90,
        "servo1_close_deg": 0,
        "servo2_open_deg": 90,
        "servo2_close_deg": 0,
        "servo3_open_deg": 90,
        "servo3_close_deg": 0,
        "servo4_open_deg": 90,
        "servo4_close_deg": 0,
        # Main-tab sequence servo option
        "seq_servo_enabled": 0,
        "seq_servo": 1,
        # Smart station final move trigger source + counts
        "smart_station_source": "home",
        "station1_carriers": 2,
        "station2_carriers": 3,
        "station3_carriers": 4,
        "station4_carriers": 5,
        # PC sequence timing
        "home_settle_s": 0.3,
        "dispense_done_s": 0.5,
        "carrier_settle_s": 0.3,
        "final_settle_s": 0.0,
        "servo_settle_s": 0.5,
        "status_poll_s": 1.0,
        "dispense_turnaround_s": 0.15,
        "motion_timeout_s": 60.0,
        # Dispenser bus
        "ping_retries": 2,
        "ping_timeout_s": 0.5,
    }

    SETTINGS_PATH = os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"),
        "MedicinePackingMachine",
        "conveyor_dispenser_ui_settings.json",
    )

    def __init__(self):
        super().__init__()
        self.title("Medicine Packing Machine - Conveyor & Dispenser Control")
        self.geometry("1220x820")
        self.minsize(1080, 720)

        self.style = ttk.Style(self)
        try:
            self.style.theme_use("clam")
        except Exception:
            pass
        self._configure_styles()

        self.log_queue: queue.Queue = queue.Queue()
        self.ui_queue: queue.Queue = queue.Queue()

        self.param_vars = {
            key: tk.StringVar(value=str(value))
            for key, value in self.PARAM_DEFAULTS.items()
        }
        self._load_parameters()

        self.conv = ConveyorController(log_callback=self._queue_log)
        self.disp = RS485BusController(baudrate=9600, log_callback=self._queue_log)
        self.disp_lock = threading.Lock()

        self.conv_connecting = False
        self.disp_connecting = False
        self.seq_running = False
        self.ping_running = False
        self.ping_stop = threading.Event()
        self.seq_stop = threading.Event()

        # Individual component control state (Control tab)
        self.manual_conv_busy = False
        self.manual_disp_busy = False
        self.manual_conv_stop = threading.Event()
        self.manual_jog_release = threading.Event()
        self.manual_conv_lock = threading.Lock()
        self.jog_active: Optional[str] = None
        self.servo_vars = [tk.StringVar(value="0") for _ in range(4)]

        # Dispenser sequence jobs: {"id": int, "qty_var": StringVar, "status_var": StringVar}
        self.jobs: List[Dict] = []
        self.job_status_labels: List[tk.Label] = []
        self.job_row_widgets: List[Dict] = []

        # Board ping state
        self.board_online: Dict[int, bool] = {}
        self.board_states: Dict[int, str] = {bid: "idle" for bid in range(1, 89)}
        self._board_last_style: Dict[int, tuple] = {}
        self.ping_counter_total = 0
        self.ping_counter_done = 0
        self._boards_redraw_pending = False

        self._build_ui()
        self.after(50, self._process_queues)
        self.refresh_ports()
        self._refresh_control_states()

        self._queue_log(
            "Machine Control UI ready. Connect Conveyor (Mega) and Dispenser (RS-485) ports.",
            "INFO",
        )

    def _configure_styles(self):
        self.style.configure("Treeview", font=("Segoe UI", 9), rowheight=26)
        self.style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"))
        self.style.configure("Success.TButton", font=("Segoe UI", 10, "bold"), foreground="#1b5e20")
        self.style.configure("Danger.TButton", font=("Segoe UI", 9, "bold"), foreground="#b71c1c")
        self.style.configure("Warning.TButton", font=("Segoe UI", 9, "bold"), foreground="#e65100")
        self.style.configure("Status.TLabel", font=("Segoe UI", 10, "bold"))
        self.style.configure("TNotebook.Tab", font=("Segoe UI", 10, "bold"), padding=(16, 6))

    # ── UI Construction ─────────────────────────────────────────────────────
    def _build_ui(self):
        top = ttk.Frame(self, padding=(10, 8, 10, 4))
        top.pack(side=tk.TOP, fill=tk.X)

        self._build_connection_panel(top)

        status_bar = ttk.Frame(self, relief=tk.SUNKEN, padding=(8, 3))
        status_bar.pack(side=tk.BOTTOM, fill=tk.X)
        self.lbl_status_msg = ttk.Label(status_bar, text="Ready.")
        self.lbl_status_msg.pack(side=tk.LEFT)
        self.lbl_clock = ttk.Label(status_bar, text="")
        self.lbl_clock.pack(side=tk.RIGHT)
        self._update_clock()

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 4))

        main_tab = ttk.Frame(self.notebook, padding=(0, 6, 0, 0))
        self.notebook.add(main_tab, text="Main")

        main = ttk.PanedWindow(main_tab, orient=tk.HORIZONTAL)
        main.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(main, padding=(0, 0, 6, 0))
        main.add(left, weight=0)
        self._build_sequence_panel(left)

        right = ttk.Frame(main, padding=(6, 0, 0, 0))
        main.add(right, weight=1)
        self._build_boards_panel(right)
        self._build_log_panel(right)

        control_tab = ttk.Frame(self.notebook, padding=(8, 8, 8, 8))
        self.notebook.add(control_tab, text="Control")
        self._build_control_tab(control_tab)

        params_tab = ttk.Frame(self.notebook, padding=(8, 8, 8, 8))
        self.notebook.add(params_tab, text="Parameters")
        self._build_parameter_tab(params_tab)

    def _build_connection_panel(self, parent):
        header = ttk.Frame(parent)
        header.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(header, text="1. Connect Hardware", font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)
        ttk.Button(header, text="↻ Refresh COM Ports", command=self.refresh_ports).pack(side=tk.RIGHT)

        panels = ttk.Frame(parent)
        panels.pack(fill=tk.X)

        # Conveyor / Arduino Mega
        conv_frame = ttk.LabelFrame(panels, text=" Conveyor (Arduino Mega USB, 115200) ", padding=6)
        conv_frame.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        ttk.Label(conv_frame, text="Port:").pack(side=tk.LEFT)
        self.combo_conv_port = ttk.Combobox(conv_frame, width=28, state="readonly")
        self.combo_conv_port.pack(side=tk.LEFT, padx=4)
        self.btn_conv_connect = ttk.Button(
            conv_frame, text="Connect", width=11, style="Accent.TButton", command=self.toggle_conveyor
        )
        self.btn_conv_connect.pack(side=tk.LEFT, padx=4)
        self.lbl_conv_status = ttk.Label(
            conv_frame, text="● Disconnected", foreground="#d9534f", style="Status.TLabel"
        )
        self.lbl_conv_status.pack(side=tk.LEFT, padx=(6, 0))

        # Dispensers / RS-485
        disp_frame = ttk.LabelFrame(panels, text=" Dispensers (USB-RS485 Adapter, 9600) ", padding=6)
        disp_frame.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        ttk.Label(disp_frame, text="Port:").pack(side=tk.LEFT)
        self.combo_disp_port = ttk.Combobox(disp_frame, width=28, state="readonly")
        self.combo_disp_port.pack(side=tk.LEFT, padx=4)
        self.btn_disp_connect = ttk.Button(
            disp_frame, text="Connect", width=11, style="Accent.TButton", command=self.toggle_dispenser
        )
        self.btn_disp_connect.pack(side=tk.LEFT, padx=4)
        self.lbl_disp_status = ttk.Label(
            disp_frame, text="● Disconnected", foreground="#d9534f", style="Status.TLabel"
        )
        self.lbl_disp_status.pack(side=tk.LEFT, padx=(6, 0))

    def _build_sequence_panel(self, parent):
        seq_frame = ttk.LabelFrame(parent, text=" 2. Dispenser Queue ", padding=8)
        seq_frame.pack(fill=tk.BOTH, expand=True)

        add_row = ttk.Frame(seq_frame)
        add_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(add_row, text="Default Qty:").pack(side=tk.LEFT)
        self.spn_default_qty = ttk.Spinbox(add_row, from_=1, to=999, width=6)
        self.spn_default_qty.set(1)
        self.spn_default_qty.pack(side=tk.LEFT, padx=(4, 8))
        self.btn_clear_jobs = ttk.Button(add_row, text="Clear All", width=9, command=self._clear_jobs)
        self.btn_clear_jobs.pack(side=tk.RIGHT, padx=2)

        ttk.Label(
            seq_frame,
            text="Ping boards first, then click a GREEN board to add/remove it from the queue.",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
            wraplength=340,
        ).pack(anchor=tk.W, pady=(0, 4))

        jobs_outer = ttk.Frame(seq_frame)
        jobs_outer.pack(fill=tk.BOTH, expand=True, pady=(2, 3))
        self.jobs_canvas = tk.Canvas(jobs_outer, height=100, highlightthickness=0, background="#fafafa")
        jobs_scroll = ttk.Scrollbar(jobs_outer, orient=tk.VERTICAL, command=self.jobs_canvas.yview)
        self.jobs_canvas.configure(yscrollcommand=jobs_scroll.set)
        self.jobs_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        jobs_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.jobs_inner = tk.Frame(self.jobs_canvas, background="#fafafa")
        jobs_window = self.jobs_canvas.create_window((0, 0), window=self.jobs_inner, anchor="nw")
        self.jobs_inner.bind(
            "<Configure>",
            lambda e: self.jobs_canvas.configure(scrollregion=self.jobs_canvas.bbox("all")),
        )
        self.jobs_canvas.bind(
            "<Configure>",
            lambda e: self.jobs_canvas.itemconfig(jobs_window, width=e.width),
        )
        self.jobs_canvas.bind("<Enter>", lambda _: self.jobs_canvas.bind_all("<MouseWheel>", self._on_jobs_wheel))
        self.jobs_canvas.bind("<Leave>", lambda _: self.jobs_canvas.unbind_all("<MouseWheel>"))

        dest_frame = ttk.LabelFrame(seq_frame, text=" 3. Final Destination ", padding=6)
        dest_frame.pack(fill=tk.X, pady=(0, 4))

        self.final_mode_var = tk.StringVar(value="rotation")
        rot_row = ttk.Frame(dest_frame)
        rot_row.pack(fill=tk.X, pady=2)
        ttk.Radiobutton(
            rot_row,
            text="Full loop:",
            variable=self.final_mode_var,
            value="rotation",
            command=lambda: self._on_final_mode_changed("rotation"),
        ).pack(side=tk.LEFT)
        self.spn_carriers = ttk.Spinbox(
            rot_row, from_=1, to=255, width=6,
            textvariable=self.param_vars["full_rotation_carriers"],
        )
        self.spn_carriers.pack(side=tk.LEFT, padx=4)
        ttk.Label(rot_row, text="carriers (16 = 1 full loop)").pack(side=tk.LEFT)

        st_row = ttk.Frame(dest_frame)
        st_row.pack(fill=tk.X, pady=2)
        ttk.Radiobutton(
            st_row,
            text="Smart station: Station",
            variable=self.final_mode_var,
            value="smart",
            command=lambda: self._on_final_mode_changed("smart"),
        ).pack(side=tk.LEFT)
        self.combo_station = ttk.Combobox(st_row, values=["1", "2", "3", "4"], width=4, state="readonly")
        self.combo_station.set("1")
        self.combo_station.pack(side=tk.LEFT, padx=4)
        self.combo_station.bind("<<ComboboxSelected>>", self._on_station_selected)
        self.lbl_smart_move = ttk.Label(st_row, text="")
        self.lbl_smart_move.pack(side=tk.LEFT, padx=(4, 0))
        for i in range(1, 5):
            self.param_vars[f"station{i}_carriers"].trace_add(
                "write", lambda *_: self._update_smart_station_label()
            )
        self.param_vars["smart_station_source"].trace_add(
            "write", lambda *_: self._update_smart_station_label()
        )

        speed_row = ttk.Frame(dest_frame)
        speed_row.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(speed_row, text="Conveyor Speed PWM:").pack(side=tk.LEFT)
        self.spn_speed = ttk.Spinbox(
            speed_row, from_=1, to=255, width=6,
            textvariable=self.param_vars["speed_pwm"],
        )
        self.spn_speed.pack(side=tk.LEFT, padx=4)
        ttk.Label(speed_row, text="   Pill drop delay:").pack(side=tk.LEFT)
        self.spn_pill_delay = ttk.Spinbox(
            speed_row, from_=0.0, to=30.0, increment=0.1, width=5,
            textvariable=self.param_vars["dispense_done_s"],
        )
        self.spn_pill_delay.pack(side=tk.LEFT, padx=4)
        ttk.Label(speed_row, text="s").pack(side=tk.LEFT)

        servo_run_frame = ttk.LabelFrame(seq_frame, text=" Servo During Run (optional) ", padding=4)
        servo_run_frame.pack(fill=tk.X, pady=(0, 4))
        self.chk_seq_servo = ttk.Checkbutton(
            servo_run_frame,
            text="Open selected servo before conveyor moves, close after final move",
            variable=self.param_vars["seq_servo_enabled"],
            onvalue="1",
            offvalue="0",
            command=self._refresh_control_states,
        )
        self.chk_seq_servo.pack(anchor=tk.W)
        servo_run_row = ttk.Frame(servo_run_frame)
        servo_run_row.pack(fill=tk.X, pady=(3, 0))
        ttk.Label(servo_run_row, text="Servo / Station to open:").pack(side=tk.LEFT)
        self.combo_seq_servo = ttk.Combobox(
            servo_run_row,
            values=["1", "2", "3", "4"],
            width=4,
            state="readonly",
            textvariable=self.param_vars["seq_servo"],
        )
        self.combo_seq_servo.pack(side=tk.LEFT, padx=4)
        ttk.Label(
            servo_run_row,
            text="(open/close angles in Control tab)",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
        ).pack(side=tk.LEFT)

        ctrl_frame = ttk.Frame(seq_frame)
        ctrl_frame.pack(fill=tk.X, pady=(2, 2))
        self.btn_start = ttk.Button(
            ctrl_frame, text="▶ START SEQUENCE", style="Success.TButton", command=self.start_sequence
        )
        self.btn_start.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        self.btn_stop = ttk.Button(
            ctrl_frame, text="⏹ STOP", style="Warning.TButton", command=self.stop_sequence
        )
        self.btn_stop.pack(side=tk.LEFT, padx=4)

        self.btn_estop = ttk.Button(
            seq_frame,
            text="⛔ EMERGENCY STOP (Conveyor + All Dispensers)",
            style="Danger.TButton",
            command=self.emergency_stop,
        )
        self.btn_estop.pack(fill=tk.X, pady=(0, 4))

        prog_frame = ttk.Frame(seq_frame)
        prog_frame.pack(fill=tk.X)
        self.prog_bar = ttk.Progressbar(prog_frame, orient=tk.HORIZONTAL, mode="determinate")
        self.prog_bar.pack(fill=tk.X, pady=(0, 2))
        self.lbl_stage = ttk.Label(
            prog_frame, text="Idle. Select dispensers, choose destination, then click START.", wraplength=360
        )
        self.lbl_stage.pack(anchor=tk.W)

        self._rebuild_jobs_ui()
        self._update_destination_widgets()

    def _build_boards_panel(self, parent):
        ping_frame = ttk.LabelFrame(parent, text=" 4. Ping All Dispenser Boards ", padding=8)
        ping_frame.pack(fill=tk.X, pady=(0, 6))

        range_row = ttk.Frame(ping_frame)
        range_row.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(range_row, text="From ID:").pack(side=tk.LEFT)
        self.spn_ping_from = ttk.Spinbox(range_row, from_=1, to=88, width=5)
        self.spn_ping_from.set(1)
        self.spn_ping_from.pack(side=tk.LEFT, padx=(2, 6))
        ttk.Label(range_row, text="To ID:").pack(side=tk.LEFT)
        self.spn_ping_to = ttk.Spinbox(range_row, from_=1, to=88, width=5)
        self.spn_ping_to.set(22)
        self.spn_ping_to.pack(side=tk.LEFT, padx=(2, 8))

        for label, s, e in [("1-22", 1, 22), ("23-44", 23, 44), ("45-66", 45, 66), ("67-88", 67, 88), ("1-88", 1, 88)]:
            ttk.Button(
                range_row, text=label, width=5, command=lambda a=s, b=e: self._set_ping_preset(a, b)
            ).pack(side=tk.LEFT, padx=1)

        action_row = ttk.Frame(ping_frame)
        action_row.pack(fill=tk.X, pady=(0, 3))
        self.btn_ping = ttk.Button(
            action_row, text="▶ PING ALL", style="Accent.TButton", command=self.start_ping_all
        )
        self.btn_ping.pack(side=tk.LEFT, padx=(0, 4))
        self.btn_ping_stop = ttk.Button(
            action_row, text="⏹ Stop Ping", style="Warning.TButton", command=self.stop_ping
        )
        self.btn_ping_stop.pack(side=tk.LEFT, padx=(0, 4))

        self.lbl_ping_status = ttk.Label(
            action_row,
            text="Ping boards first, then click a GREEN board to add/remove it in the queue.",
        )
        self.lbl_ping_status.pack(side=tk.LEFT, fill=tk.X, expand=True)
        action_row.bind(
            "<Configure>",
            lambda e: self.lbl_ping_status.configure(wraplength=max(160, e.width - 190)),
        )

        grid_outer = ttk.Frame(ping_frame)
        grid_outer.pack(fill=tk.X)
        self.boards_canvas = tk.Canvas(
            grid_outer, height=232, highlightthickness=0, background="#fafafa"
        )
        self.boards_canvas.pack(fill=tk.X, expand=True)
        self.boards_canvas.bind("<Configure>", lambda _e: self._schedule_boards_redraw())
        self.boards_canvas.bind("<Button-1>", self._on_boards_canvas_click)
        self.boards_canvas.bind("<Motion>", self._on_boards_canvas_motion)
        self._board_rect_ids: Dict[int, int] = {}
        self._board_text_ids: Dict[int, int] = {}
        self._schedule_boards_redraw()

    # ── Board Grid (single Canvas for fast resize) ──────────────────────────
    BOARD_COLS = 11
    BOARD_ROWS = 8
    BOARD_GAP = 3

    def _board_cell_geometry(self):
        w = max(self.boards_canvas.winfo_width(), self.BOARD_COLS * 40)
        h = max(self.boards_canvas.winfo_height(), self.BOARD_ROWS * 22)
        gap = self.BOARD_GAP
        cell_w = (w - gap * (self.BOARD_COLS + 1)) / self.BOARD_COLS
        cell_h = (h - gap * (self.BOARD_ROWS + 1)) / self.BOARD_ROWS
        return gap, cell_w, cell_h

    def _board_id_at(self, x: int, y: int) -> Optional[int]:
        gap, cell_w, cell_h = self._board_cell_geometry()
        col = int((x - gap) // (cell_w + gap))
        row = int((y - gap) // (cell_h + gap))
        if col < 0 or col >= self.BOARD_COLS or row < 0 or row >= self.BOARD_ROWS:
            return None
        cell_x = gap + col * (cell_w + gap)
        cell_y = gap + row * (cell_h + gap)
        if x > cell_x + cell_w or y > cell_y + cell_h:
            return None
        bid = row * self.BOARD_COLS + col + 1
        return bid if 1 <= bid <= 88 else None

    def _schedule_boards_redraw(self):
        if self._boards_redraw_pending:
            return
        self._boards_redraw_pending = True
        self.after_idle(self._draw_boards_grid)

    def _draw_boards_grid(self):
        self._boards_redraw_pending = False
        canvas = self.boards_canvas
        gap, cell_w, cell_h = self._board_cell_geometry()
        queued = {j["id"] for j in self.jobs}
        font = ("Segoe UI", 9, "bold")

        for bid in range(1, 89):
            row = (bid - 1) // self.BOARD_COLS
            col = (bid - 1) % self.BOARD_COLS
            x1 = gap + col * (cell_w + gap)
            y1 = gap + row * (cell_h + gap)
            x2 = x1 + cell_w
            y2 = y1 + cell_h

            state = self.board_states.get(bid, "idle")
            if state == "online":
                if bid in queued:
                    fill, fg, outline, width = "#2e7d32", "#ffffff", "#1b5e20", 2
                    label = f"{bid} ✓"
                else:
                    fill, fg, outline, width = "#c8e6c9", "#1b5e20", "#66bb6a", 1
                    label = str(bid)
            elif state == "pinging":
                fill, fg, outline, width = "#fff8e1", "#e65100", "#ffca28", 1
                label = str(bid)
            elif state == "offline":
                fill, fg, outline, width = "#ffebee", "#b71c1c", "#ef9a9a", 1
                label = str(bid)
            else:
                fill, fg, outline, width = "#eceff1", "#90a4ae", "#cfd8dc", 1
                label = str(bid)

            cx = (x1 + x2) / 2
            cy = (y1 + y2) / 2
            style_key = (fill, fg, outline, width, label)
            rect_id = self._board_rect_ids.get(bid)
            if rect_id is None:
                rect_id = canvas.create_rectangle(
                    x1, y1, x2, y2, fill=fill, outline=outline, width=width
                )
                text_id = canvas.create_text(cx, cy, text=label, fill=fg, font=font)
                self._board_rect_ids[bid] = rect_id
                self._board_text_ids[bid] = text_id
                self._board_last_style[bid] = style_key
            else:
                canvas.coords(rect_id, x1, y1, x2, y2)
                text_id = self._board_text_ids[bid]
                canvas.coords(text_id, cx, cy)
                if self._board_last_style.get(bid) != style_key:
                    canvas.itemconfigure(rect_id, fill=fill, outline=outline, width=width)
                    canvas.itemconfigure(text_id, text=label, fill=fg)
                    self._board_last_style[bid] = style_key

    def _on_boards_canvas_click(self, event):
        bid = self._board_id_at(event.x, event.y)
        if bid is None:
            return
        if self.board_states.get(bid) != "online":
            return
        self._on_board_click(bid)

    def _on_boards_canvas_motion(self, event):
        bid = self._board_id_at(event.x, event.y)
        clickable = bid is not None and self.board_states.get(bid) == "online"
        self.boards_canvas.configure(cursor="hand2" if clickable else "")

    def _build_log_panel(self, parent):
        log_frame = ttk.LabelFrame(parent, text=" 5. Live Log ", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=True)

        log_ctrl = ttk.Frame(log_frame)
        log_ctrl.pack(fill=tk.X, pady=(0, 3))
        self.chk_autoscroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(log_ctrl, text="Auto-scroll", variable=self.chk_autoscroll).pack(side=tk.LEFT)
        ttk.Button(log_ctrl, text="Clear Log", command=self._clear_log).pack(side=tk.RIGHT)

        log_container = ttk.Frame(log_frame)
        log_container.pack(fill=tk.BOTH, expand=True)
        self.txt_log = tk.Text(
            log_container,
            wrap=tk.WORD,
            font=("Consolas", 9),
            height=10,
            width=40,
            background="#1e1e1e",
            foreground="#d4d4d4",
            insertbackground="white",
        )
        sb = ttk.Scrollbar(log_container, orient=tk.VERTICAL, command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=sb.set)
        self.txt_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        self.txt_log.tag_configure("TIME", foreground="#888888")
        self.txt_log.tag_configure("TX", foreground="#4fc1ff")
        self.txt_log.tag_configure("RX", foreground="#dcdcaa")
        self.txt_log.tag_configure("PASS", foreground="#4ec9b0", font=("Consolas", 9, "bold"))
        self.txt_log.tag_configure("FAIL", foreground="#f44747", font=("Consolas", 9, "bold"))
        self.txt_log.tag_configure("RETRY", foreground="#ce9178")
        self.txt_log.tag_configure("INFO", foreground="#9cdcfe")
        self.txt_log.tag_configure("WARN", foreground="#d7ba7d")
        self.txt_log.tag_configure("ERROR", foreground="#f44747")

    # ── Individual Component Control Tab ───────────────────────────────────
    def _build_control_tab(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=1)
        parent.rowconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)

        # Conveyor panel
        conv_frame = ttk.LabelFrame(parent, text=" Conveyor (Arduino Mega) ", padding=10)
        conv_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 6))

        ttk.Label(
            conv_frame,
            text="Move the conveyor directly. Hold MOVE LEFT / MOVE RIGHT to jog (release to stop), or use HOME.",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
            wraplength=470,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 6))

        jog_row = ttk.Frame(conv_frame)
        jog_row.pack(fill=tk.X, pady=2)
        ttk.Label(jog_row, text="Manual jog:").pack(side=tk.LEFT)
        self.btn_manual_left = ttk.Button(jog_row, text="◀ MOVE LEFT", width=13)
        self.btn_manual_left.pack(side=tk.LEFT, padx=(4, 2))
        self.btn_manual_left.bind(
            "<ButtonPress-1>", lambda _e: self._start_manual_jog("LEFT")
        )
        self.btn_manual_right = ttk.Button(jog_row, text="MOVE RIGHT ▶", width=13)
        self.btn_manual_right.pack(side=tk.LEFT, padx=(2, 2))
        self.btn_manual_right.bind(
            "<ButtonPress-1>", lambda _e: self._start_manual_jog("RIGHT")
        )
        self.btn_manual_home = ttk.Button(
            jog_row,
            text="⌂ HOME",
            width=9,
            style="Accent.TButton",
            command=lambda: self._manual_conv_motion("HOME", "DONE HOME"),
        )
        self.btn_manual_home.pack(side=tk.LEFT, padx=(4, 0))
        self.bind_all("<ButtonRelease-1>", self._on_global_mouse_release, add="+")

        move_row = ttk.Frame(conv_frame)
        move_row.pack(fill=tk.X, pady=2)
        ttk.Label(move_row, text="MOVE").pack(side=tk.LEFT)
        self.spn_manual_move = ttk.Spinbox(move_row, from_=1, to=255, width=5)
        self.spn_manual_move.set(1)
        self.spn_manual_move.pack(side=tk.LEFT, padx=(4, 2))
        ttk.Label(move_row, text="carriers").pack(side=tk.LEFT)
        self.btn_manual_move = ttk.Button(
            move_row, text="Go", width=5, command=self._manual_conv_move_clicked
        )
        self.btn_manual_move.pack(side=tk.LEFT, padx=(4, 0))
        ttk.Label(
            move_row,
            text="  (LEFT = reverse, RIGHT = forward)",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
        ).pack(side=tk.LEFT, padx=(8, 0))

        station_row = ttk.Frame(conv_frame)
        station_row.pack(fill=tk.X, pady=2)
        ttk.Label(station_row, text="STATION sensor:").pack(side=tk.LEFT)
        self.combo_manual_station = ttk.Combobox(
            station_row, values=["1", "2", "3", "4"], width=4, state="readonly"
        )
        self.combo_manual_station.set("1")
        self.combo_manual_station.pack(side=tk.LEFT, padx=4)
        self.btn_manual_station = ttk.Button(
            station_row,
            text="Move to Station",
            width=16,
            command=self._manual_conv_station_clicked,
        )
        self.btn_manual_station.pack(side=tk.LEFT, padx=(4, 0))
        ttk.Label(station_row, text="  (Photo D38-D41)").pack(side=tk.LEFT)

        speed_row = ttk.Frame(conv_frame)
        speed_row.pack(fill=tk.X, pady=2)
        ttk.Label(speed_row, text="Speed PWM:").pack(side=tk.LEFT)
        self.spn_manual_speed = ttk.Spinbox(
            speed_row,
            from_=1,
            to=255,
            width=6,
            textvariable=self.param_vars["speed_pwm"],
        )
        self.spn_manual_speed.pack(side=tk.LEFT, padx=(4, 4))
        self.btn_manual_speed = ttk.Button(
            speed_row, text="Set Speed", width=10, command=self._manual_set_speed
        )
        self.btn_manual_speed.pack(side=tk.LEFT)

        action_row = ttk.Frame(conv_frame)
        action_row.pack(fill=tk.X, pady=(6, 2))
        self.btn_manual_read_status = ttk.Button(
            action_row,
            text="Read Conveyor STATUS",
            command=self._manual_read_conveyor_status,
        )
        self.btn_manual_read_status.pack(side=tk.LEFT)
        self.btn_manual_stop = ttk.Button(
            action_row,
            text="⏹ STOP CONVEYOR",
            style="Warning.TButton",
            command=self._manual_conv_stop_clicked,
        )
        self.btn_manual_stop.pack(side=tk.LEFT, padx=(6, 0))

        self.lbl_manual_conv_status = ttk.Label(
            conv_frame,
            text="Conveyor not connected.",
            foreground="#777",
            wraplength=490,
            justify=tk.LEFT,
        )
        self.lbl_manual_conv_status.pack(anchor=tk.W, fill=tk.X, pady=(8, 0))

        # Servo panel
        servo_frame = ttk.LabelFrame(parent, text=" Servo Motors (D48-D51) ", padding=10)
        servo_frame.grid(row=1, column=0, sticky="nsew", padx=(0, 6), pady=(6, 0))
        ttk.Label(
            servo_frame,
            text="Set each servo's Open/Close angle, then use Open/Close/Set (SERVO <n> <angle>).",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
        ).pack(anchor=tk.W, pady=(0, 2))

        self.servo_spinboxes = []
        self.servo_set_buttons = []
        self.servo_open_spinboxes = []
        self.servo_close_spinboxes = []
        self.servo_open_buttons = []
        self.servo_close_buttons = []
        for i in range(4):
            n = i + 1
            row = ttk.Frame(servo_frame)
            row.pack(fill=tk.X, pady=2)
            ttk.Label(row, text=f"Servo {n} (D{48 + i}):").pack(side=tk.LEFT)
            ttk.Label(row, text="Open").pack(side=tk.LEFT, padx=(2, 0))
            open_spn = ttk.Spinbox(
                row,
                from_=0,
                to=180,
                width=4,
                textvariable=self.param_vars[f"servo{n}_open_deg"],
            )
            open_spn.pack(side=tk.LEFT, padx=(2, 4))
            ttk.Label(row, text="Close").pack(side=tk.LEFT)
            close_spn = ttk.Spinbox(
                row,
                from_=0,
                to=180,
                width=4,
                textvariable=self.param_vars[f"servo{n}_close_deg"],
            )
            close_spn.pack(side=tk.LEFT, padx=(2, 4))
            ttk.Label(row, text="Any").pack(side=tk.LEFT)
            spn = ttk.Spinbox(row, from_=0, to=180, width=4, textvariable=self.servo_vars[i])
            spn.pack(side=tk.LEFT, padx=(2, 4))
            btn_open = ttk.Button(
                row,
                text="Open",
                width=5,
                command=lambda serv=n: self._manual_set_servo_named(
                    serv, f"servo{serv}_open_deg", "open"
                ),
            )
            btn_open.pack(side=tk.LEFT, padx=(2, 0))
            btn_close = ttk.Button(
                row,
                text="Close",
                width=5,
                command=lambda serv=n: self._manual_set_servo_named(
                    serv, f"servo{serv}_close_deg", "close"
                ),
            )
            btn_close.pack(side=tk.LEFT, padx=(2, 0))
            btn = ttk.Button(
                row,
                text="Set",
                width=4,
                command=lambda serv=n: self._manual_set_servo(serv),
            )
            btn.pack(side=tk.LEFT, padx=(2, 0))
            self.servo_open_spinboxes.append(open_spn)
            self.servo_close_spinboxes.append(close_spn)
            self.servo_open_buttons.append(btn_open)
            self.servo_close_buttons.append(btn_close)
            self.servo_spinboxes.append(spn)
            self.servo_set_buttons.append(btn)

        # Individual dispenser panel
        disp_frame = ttk.LabelFrame(
            parent, text=" Individual Dispenser Board (RS-485) ", padding=10
        )
        disp_frame.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(6, 0))

        ttk.Label(
            disp_frame,
            text="Talk directly to one dispenser board. Ping verifies the board is online.",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
            wraplength=470,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 6))

        id_row = ttk.Frame(disp_frame)
        id_row.pack(fill=tk.X, pady=2)
        ttk.Label(id_row, text="Board ID:").pack(side=tk.LEFT)
        self.spn_manual_id = ttk.Spinbox(id_row, from_=1, to=88, width=6)
        self.spn_manual_id.set(1)
        self.spn_manual_id.pack(side=tk.LEFT, padx=(4, 10))
        ttk.Label(id_row, text="Pills:").pack(side=tk.LEFT)
        self.spn_manual_qty = ttk.Spinbox(id_row, from_=1, to=999, width=6)
        self.spn_manual_qty.set(1)
        self.spn_manual_qty.pack(side=tk.LEFT, padx=(4, 0))

        btn_row = ttk.Frame(disp_frame)
        btn_row.pack(fill=tk.X, pady=(6, 2))
        self.btn_manual_ping = ttk.Button(
            btn_row, text="Ping Board", style="Accent.TButton", command=self._manual_disp_ping
        )
        self.btn_manual_ping.pack(side=tk.LEFT)
        self.btn_manual_dispense = ttk.Button(
            btn_row, text="Dispense", command=self._manual_disp_dispense
        )
        self.btn_manual_dispense.pack(side=tk.LEFT, padx=(6, 0))
        self.btn_manual_status = ttk.Button(
            btn_row, text="Read Status", command=self._manual_disp_status
        )
        self.btn_manual_status.pack(side=tk.LEFT, padx=(6, 0))
        self.btn_manual_reset = ttk.Button(
            btn_row,
            text="Reset Motor",
            style="Warning.TButton",
            command=self._manual_disp_reset,
        )
        self.btn_manual_reset.pack(side=tk.LEFT, padx=(6, 0))

        led_row = ttk.Frame(disp_frame)
        led_row.pack(fill=tk.X, pady=(8, 2))
        ttk.Label(led_row, text="Board LED:").pack(side=tk.LEFT)
        self.combo_manual_led = ttk.Combobox(
            led_row,
            values=[
                "RED", "GREEN", "BLUE", "YELLOW", "ORANGE",
                "PURPLE", "WHITE", "OFF", "NORMAL",
            ],
            width=10,
            state="readonly",
        )
        self.combo_manual_led.set("NORMAL")
        self.combo_manual_led.pack(side=tk.LEFT, padx=(4, 4))
        self.btn_manual_led = ttk.Button(
            led_row, text="Set LED", width=9, command=self._manual_disp_led
        )
        self.btn_manual_led.pack(side=tk.LEFT)

        self.lbl_manual_disp_status = ttk.Label(
            disp_frame,
            text="Dispenser bus not connected.",
            foreground="#777",
            wraplength=490,
            justify=tk.LEFT,
        )
        self.lbl_manual_disp_status.pack(anchor=tk.W, fill=tk.X, pady=(10, 0))

        # Global emergency stop at the bottom of the Control tab
        estop_row = ttk.Frame(parent)
        estop_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.btn_control_estop = ttk.Button(
            estop_row,
            text="⛔ EMERGENCY STOP (Conveyor + All Dispensers)",
            style="Danger.TButton",
            command=self.emergency_stop,
        )
        self.btn_control_estop.pack(fill=tk.X)

    # ── Parameters Tab ──────────────────────────────────────────────────────
    def _build_parameter_tab(self, parent):
        columns = ttk.Frame(parent)
        columns.pack(fill=tk.BOTH, expand=True)
        columns.columnconfigure(0, weight=1)
        columns.columnconfigure(1, weight=1)
        columns.rowconfigure(0, weight=1)
        columns.rowconfigure(1, weight=1)

        fw_frame = ttk.LabelFrame(columns, text=" Arduino Mega Firmware Parameters ", padding=10)
        fw_frame.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 8))
        seq_frame = ttk.LabelFrame(columns, text=" Sequence Timing (PC) ", padding=10)
        seq_frame.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        disp_frame = ttk.LabelFrame(columns, text=" Dispenser Bus / Preflight ", padding=10)
        disp_frame.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=(8, 0))

        fw_rows = [
            ("Motor speed", "speed_pwm", 1, 255, 1, "PWM"),
            ("Full rotation", "full_rotation_carriers", 1, 255, 1, "carriers"),
            ("Acceleration", "accel", 1, 255, 1, "PWM / ramp"),
            ("Deceleration", "decel", 1, 255, 1, "PWM / ramp"),
            ("Fast deceleration", "fast_decel", 1, 255, 1, "PWM / ramp"),
            ("Ramp interval", "ramp_ms", 1, 1000, 1, "ms"),
            ("Carrier edge debounce", "edge_debounce_ms", 0, 5000, 10, "ms"),
            ("Sensor timeout", "sensor_timeout_ms", 1000, 120000, 500, "ms"),
            ("Button long press", "long_press_ms", 100, 10000, 50, "ms"),
            ("Servo idle angle", "servo_idle_deg", 0, 180, 1, "deg"),
            ("Servo toggle angle", "servo_toggle_deg", 0, 180, 1, "deg"),
        ]
        for row, args in enumerate(fw_rows):
            self._add_param_row(fw_frame, row, *args)

        ttk.Label(
            fw_frame,
            text="These are pushed to the Arduino Mega when you click Apply\nor when a sequence starts. Firmware must be station_test_4_conveyor_dispenser.",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
            justify=tk.LEFT,
        ).grid(row=len(fw_rows), column=0, columnspan=3, sticky="w", pady=(8, 0))

        seq_rows = [
            ("Settle after HOME", "home_settle_s", 0.0, 30.0, 0.1, "s"),
            ("Pill drop delay (after DONE)", "dispense_done_s", 0.0, 30.0, 0.1, "s"),
            ("Settle after carrier move", "carrier_settle_s", 0.0, 30.0, 0.1, "s"),
            ("Settle after final move", "final_settle_s", 0.0, 30.0, 0.1, "s"),
            ("Servo open/close settle", "servo_settle_s", 0.0, 30.0, 0.1, "s"),
            ("Status poll interval", "status_poll_s", 0.1, 10.0, 0.1, "s"),
            ("Dispenser TX->RX delay", "dispense_turnaround_s", 0.0, 2.0, 0.01, "s"),
            ("Conveyor motion timeout", "motion_timeout_s", 5.0, 600.0, 1.0, "s"),
        ]
        for row, args in enumerate(seq_rows):
            self._add_param_row(seq_frame, row, *args)

        ttk.Label(
            seq_frame,
            text="Timing is handled by the PC UI between serial commands.",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
        ).grid(row=len(seq_rows), column=0, columnspan=3, sticky="w", pady=(8, 0))

        disp_rows = [
            ("Ping retries", "ping_retries", 0, 10, 1, "attempts"),
            ("Ping timeout", "ping_timeout_s", 0.1, 5.0, 0.1, "s"),
        ]
        for row, args in enumerate(disp_rows):
            self._add_param_row(disp_frame, row, *args)

        note_row = len(disp_rows)
        ttk.Label(
            disp_frame,
            text="Preflight checks each queued dispenser before the sequence starts.",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
        ).grid(row=note_row, column=0, columnspan=3, sticky="w", pady=(8, 0))

        smart_row = ttk.Frame(disp_frame)
        smart_row.grid(row=note_row + 1, column=0, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Label(smart_row, text="Smart station sensor triggers:").pack(side=tk.LEFT)
        for i in range(1, 5):
            ttk.Label(smart_row, text=f"S{i}").pack(side=tk.LEFT, padx=(8, 2))
            ttk.Spinbox(
                smart_row,
                from_=1,
                to=255,
                width=4,
                textvariable=self.param_vars[f"station{i}_carriers"],
            ).pack(side=tk.LEFT)
        smart_src_row = ttk.Frame(disp_frame)
        smart_src_row.grid(row=note_row + 2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(smart_src_row, text="Smart station trigger source:").pack(side=tk.LEFT)
        ttk.Radiobutton(
            smart_src_row,
            text="HOME sensor (MOVE N)",
            variable=self.param_vars["smart_station_source"],
            value="home",
        ).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Radiobutton(
            smart_src_row,
            text="Station k sensor (STATION k N)",
            variable=self.param_vars["smart_station_source"],
            value="station",
        ).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Label(
            disp_frame,
            text="HOME sensor: counts HOME sensor triggers with MOVE <N>.\nStation k sensor: counts target station sensor triggers with STATION <k> <N>.",
            font=("Segoe UI", 8, "italic"),
            foreground="#555",
            justify=tk.LEFT,
        ).grid(row=note_row + 3, column=0, columnspan=3, sticky="w", pady=(6, 0))

        actions = ttk.Frame(parent)
        actions.pack(fill=tk.X, pady=(10, 0))
        self.btn_apply_params = ttk.Button(
            actions, text="Apply to Arduino", style="Accent.TButton", command=self._apply_parameters
        )
        self.btn_apply_params.pack(side=tk.LEFT)
        self.btn_read_params = ttk.Button(
            actions, text="Read from Arduino", command=self._read_parameters_from_arduino
        )
        self.btn_read_params.pack(side=tk.LEFT, padx=(6, 0))
        self.btn_reset_params = ttk.Button(
            actions, text="Reset Defaults", command=self._reset_parameters
        )
        self.btn_reset_params.pack(side=tk.LEFT, padx=(6, 0))

        self.lbl_param_status = ttk.Label(
            actions,
            text="Settings are saved automatically.",
            foreground="#555",
        )
        self.lbl_param_status.pack(side=tk.LEFT, padx=(12, 0))

    def _add_param_row(self, parent, row, label, key, from_, to, increment, unit):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Spinbox(
            parent,
            from_=from_,
            to=to,
            increment=increment,
            width=10,
            textvariable=self.param_vars[key],
        ).grid(row=row, column=1, sticky="w", pady=3)
        ttk.Label(parent, text=unit, foreground="#555").grid(
            row=row, column=2, sticky="w", padx=(6, 0), pady=3
        )

    def _load_parameters(self):
        try:
            with open(self.SETTINGS_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        for key, value in data.items():
            if key in self.param_vars:
                self.param_vars[key].set(str(value))

    def _save_parameters(self):
        data = {}
        for key, var in self.param_vars.items():
            raw = var.get().strip()
            try:
                data[key] = float(raw) if "." in raw else int(raw)
            except ValueError:
                data[key] = raw
        try:
            os.makedirs(os.path.dirname(self.SETTINGS_PATH), exist_ok=True)
            with open(self.SETTINGS_PATH, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
        except Exception as ex:
            self._queue_log(f"Could not save parameter settings: {ex}", "WARN")

    def _param_int(self, key: str, min_value: int, max_value: int) -> int:
        try:
            value = int(float(self.param_vars[key].get()))
        except ValueError:
            value = int(self.PARAM_DEFAULTS[key])
        value = max(min_value, min(max_value, value))
        self.param_vars[key].set(str(value))
        return value

    def _param_float(self, key: str, min_value: float, max_value: float) -> float:
        try:
            value = float(self.param_vars[key].get())
        except ValueError:
            value = float(self.PARAM_DEFAULTS[key])
        value = max(min_value, min(max_value, value))
        self.param_vars[key].set(f"{value:g}")
        return value

    def _firmware_parameter_commands(self):
        return [
            ("SET_SPEED", self._param_int("speed_pwm", 1, 255)),
            ("SET_CARRIERS", self._param_int("full_rotation_carriers", 1, 255)),
            ("SET_ACCEL", self._param_int("accel", 1, 255)),
            ("SET_DECEL", self._param_int("decel", 1, 255)),
            ("SET_FAST_DECEL", self._param_int("fast_decel", 1, 255)),
            ("SET_RAMP_MS", self._param_int("ramp_ms", 1, 1000)),
            ("SET_EDGE_DEBOUNCE", self._param_int("edge_debounce_ms", 0, 5000)),
            ("SET_TIMEOUT", self._param_int("sensor_timeout_ms", 1000, 120000)),
            ("SET_LONG_PRESS", self._param_int("long_press_ms", 100, 10000)),
            ("SET_SERVO_IDLE", self._param_int("servo_idle_deg", 0, 180)),
            ("SET_SERVO_TOGGLE", self._param_int("servo_toggle_deg", 0, 180)),
        ]

    def _push_firmware_parameters(self, stop_event=None, commands=None):
        failures = []
        for name, value in (commands if commands is not None else self._firmware_parameter_commands()):
            if stop_event and stop_event.is_set():
                break
            ok, resp = self.conv.query(
                f"{name} {value}",
                expected_prefixes=(f"OK {name}",),
                timeout=1.5,
                retries=1,
                stop_event=stop_event,
            )
            if not ok:
                failures.append(f"{name} {value}: {resp}")
                self._queue_log(f"Firmware setting failed: {name} {value} -> {resp}", "WARN")
        return failures

    def _apply_parameters(self):
        self._save_parameters()
        if not self.conv.is_connected():
            self.lbl_param_status.configure(
                text="Saved locally. Connect the Arduino Mega to apply.", foreground="#e65100"
            )
            self._queue_log("Parameters saved locally; conveyor is not connected.", "WARN")
            return
        self.btn_apply_params.configure(state=tk.DISABLED)
        self.lbl_param_status.configure(text="Applying firmware parameters...", foreground="#555")
        commands = self._firmware_parameter_commands()

        def _worker():
            self.ui_queue.put(
                ("params_applied", self._push_firmware_parameters(commands=commands))
            )

        threading.Thread(target=_worker, daemon=True).start()

    def _read_parameters_from_arduino(self):
        if not self.conv.is_connected():
            self.lbl_param_status.configure(
                text="Connect the Arduino Mega first.", foreground="#e65100"
            )
            return
        self.btn_read_params.configure(state=tk.DISABLED)
        self.lbl_param_status.configure(text="Reading firmware parameters...", foreground="#555")

        def _worker():
            ok, data = self.conv.get_status(timeout=2.0)
            self.ui_queue.put(("params_read", ok, data))

        threading.Thread(target=_worker, daemon=True).start()

    def _reset_parameters(self):
        for key, value in self.PARAM_DEFAULTS.items():
            self.param_vars[key].set(str(value))
        self._save_parameters()
        self.lbl_param_status.configure(
            text="Defaults restored. Click Apply to send them to the Arduino.", foreground="#555"
        )

    # ── Individual Component Control Actions ────────────────────────────────
    def _manual_board_id(self) -> int:
        try:
            bid = int(float(self.spn_manual_id.get()))
        except ValueError:
            bid = 1
        bid = max(1, min(88, bid))
        self.spn_manual_id.set(str(bid))
        return bid

    def _manual_conv_ready(self) -> bool:
        if not self.conv.is_connected():
            self._set_manual_conv_status("Connect the conveyor (Arduino Mega) first.", "#e65100")
            return False
        if self.seq_running or self.ping_running:
            self._set_manual_conv_status("Busy: finish or stop the running sequence/ping first.", "#e65100")
            return False
        return not self.manual_conv_busy

    def _manual_disp_ready(self) -> bool:
        if not self.disp.is_connected():
            self._set_manual_disp_status("Connect the dispenser RS-485 adapter first.", "#e65100")
            return False
        if self.seq_running or self.ping_running:
            self._set_manual_disp_status("Busy: finish or stop the running sequence/ping first.", "#e65100")
            return False
        return not self.manual_disp_busy

    def _set_manual_conv_status(self, text: str, color: str = "#555"):
        self.lbl_manual_conv_status.configure(text=text, foreground=color)

    def _set_manual_disp_status(self, text: str, color: str = "#555"):
        self.lbl_manual_disp_status.configure(text=text, foreground=color)

    def _manual_conv_motion(self, cmd: str, done_line: str):
        if not self._manual_conv_ready():
            return
        timeout = self._param_float("motion_timeout_s", 5.0, 600.0)
        self.manual_conv_stop.clear()
        self.manual_conv_busy = True
        self._set_manual_conv_status(f"Running {cmd} ...", "#0d47a1")
        self._refresh_control_states()

        def _worker():
            ok, resp = self.conv.wait_motion(
                cmd, done_line, timeout=timeout, stop_event=self.manual_conv_stop
            )
            self.ui_queue.put(("manual_conv_done", cmd, ok, resp))

        threading.Thread(target=_worker, daemon=True).start()

    def _manual_conv_move_clicked(self):
        try:
            n = int(float(self.spn_manual_move.get()))
        except ValueError:
            messagebox.showerror("Invalid Move", "Carriers must be 1-255.")
            return
        if n < 1 or n > 255:
            messagebox.showerror("Invalid Move", "Carriers must be 1-255.")
            return
        self.spn_manual_move.set(str(n))
        self._manual_conv_motion(f"MOVE {n}", f"DONE MOVE {n}")

    def _manual_conv_station_clicked(self):
        try:
            k = int(float(self.combo_manual_station.get()))
        except ValueError:
            k = 1
        if k < 1 or k > 4:
            messagebox.showerror("Invalid Station", "Station must be 1-4.")
            return
        self._manual_conv_motion(f"STATION {k}", f"DONE STATION {k}")

    def _manual_conv_stop_clicked(self):
        if not self.conv.is_connected():
            return
        self.manual_conv_stop.set()
        if self.jog_active is not None:
            self._set_manual_conv_status("Stopping manual jog...", "#e65100")
            self.manual_jog_release.set()
            self._queue_log("Manual jog STOP requested.", "WARN")
            return
        self._set_manual_conv_status("STOP sent to conveyor.", "#e65100")
        self._queue_log("Manual conveyor STOP sent.", "WARN")

        def _worker():
            self.conv.send_stop()

        threading.Thread(target=_worker, daemon=True).start()

    def _start_manual_jog(self, direction: str):
        if self.jog_active is not None:
            return
        if not self._manual_conv_ready():
            return
        cmd = "JOG_LEFT" if direction == "LEFT" else "JOG_RIGHT"
        self.manual_jog_release.clear()
        self.manual_conv_busy = True
        self.jog_active = direction
        self._set_manual_conv_status(
            f"Jogging {direction} ({cmd}) - release button to stop...", "#0d47a1"
        )
        self._queue_log(f"Manual jog {direction} started.", "INFO")
        self._refresh_control_states()

        def _worker():
            ok, resp = self.conv.query(
                cmd,
                expected_prefixes=(f"OK {cmd}",),
                timeout=1.5,
                retries=1,
            )
            if not ok:
                self.ui_queue.put(("manual_jog_done", direction, False, resp))
                return
            self.manual_jog_release.wait()
            self.manual_jog_release.clear()
            stop_ok, stop_resp = self.conv.stop_and_wait(timeout=3.0)
            if stop_ok:
                self.ui_queue.put(("manual_jog_done", direction, True, "DONE STOP"))
            else:
                self.ui_queue.put(("manual_jog_done", direction, False, f"STOP: {stop_resp}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_global_mouse_release(self, _event=None):
        if self.jog_active is not None:
            self.manual_jog_release.set()

    def _manual_read_conveyor_status(self):
        if not self._manual_conv_ready():
            return
        self.manual_conv_busy = True
        self._set_manual_conv_status("Reading conveyor STATUS...", "#0d47a1")
        self._refresh_control_states()

        def _worker():
            ok, data = self.conv.get_status(timeout=1.5)
            self.ui_queue.put(("manual_conv_status", ok, data))

        threading.Thread(target=_worker, daemon=True).start()

    def _manual_set_speed(self):
        if not self._manual_conv_ready():
            return
        speed = self._param_int("speed_pwm", 1, 255)
        self.manual_conv_busy = True
        self._set_manual_conv_status(f"Setting speed PWM to {speed}...", "#0d47a1")
        self._refresh_control_states()

        def _worker():
            ok, resp = self.conv.query(
                f"SET_SPEED {speed}",
                expected_prefixes=("OK SET_SPEED",),
                timeout=1.5,
                retries=1,
            )
            self.ui_queue.put(("manual_conv_done", f"SET_SPEED {speed}", ok, resp))

        threading.Thread(target=_worker, daemon=True).start()

    def _manual_set_servo(self, servo_num: int):
        self._manual_set_servo_angle(servo_num, self.servo_vars[servo_num - 1], "manual")

    def _manual_set_servo_named(self, servo_num: int, angle_key: str, action: str):
        self._manual_set_servo_angle(servo_num, self.param_vars[angle_key], action)

    def _manual_set_servo_angle(self, servo_num: int, angle_var: tk.StringVar, action: str):
        if not self._manual_conv_ready():
            return
        try:
            angle = int(float(angle_var.get()))
        except ValueError:
            messagebox.showerror("Invalid Servo Angle", "Servo angle must be 0-180 degrees.")
            return
        if angle < 0 or angle > 180:
            messagebox.showerror("Invalid Servo Angle", "Servo angle must be 0-180 degrees.")
            return
        angle_var.set(str(angle))
        self.manual_conv_busy = True
        self._set_manual_conv_status(
            f"Setting servo {servo_num} {action} to {angle}°...", "#0d47a1"
        )
        self._refresh_control_states()

        def _worker():
            ok, resp = self.conv.query(
                f"SERVO {servo_num} {angle}",
                expected_prefixes=("OK SERVO",),
                timeout=1.5,
                retries=1,
            )
            self.ui_queue.put(("manual_servo_done", servo_num, angle, ok, resp, action))

        threading.Thread(target=_worker, daemon=True).start()

    def _start_manual_disp_op(self, action: str, label: str, worker_fn):
        self.manual_disp_busy = True
        self._set_manual_disp_status(label, "#0d47a1")
        self._refresh_control_states()

        def _worker():
            try:
                with self.disp_lock:
                    ok, message, raw = worker_fn()
            except Exception as ex:
                ok, message, raw = False, f"{action} error: {ex}", str(ex)
            self.ui_queue.put(("manual_disp_done", action, ok, message, raw))

        threading.Thread(target=_worker, daemon=True).start()

    def _manual_disp_ping(self):
        if not self._manual_disp_ready():
            return
        bid = self._manual_board_id()
        retries = self._param_int("ping_retries", 0, 10)
        timeout = self._param_float("ping_timeout_s", 0.1, 5.0)

        def _op():
            res = self.disp.ping_board(bid, retries=retries, timeout=timeout)
            if res.success:
                return (
                    True,
                    f"Board {bid} ONLINE (v{res.version or '?'}, {res.response_time_ms:.0f} ms)",
                    res.raw_response,
                )
            return False, f"Board {bid} OFFLINE ({res.error_msg})", res.error_msg

        self._start_manual_disp_op(f"Ping board {bid}", f"Pinging board {bid}...", _op)

    def _manual_disp_dispense(self):
        if not self._manual_disp_ready():
            return
        bid = self._manual_board_id()
        try:
            qty = int(float(self.spn_manual_qty.get()))
        except ValueError:
            qty = 1
        if qty < 1 or qty > 999:
            messagebox.showerror("Invalid Quantity", "Quantity must be 1-999.")
            return
        self.spn_manual_qty.set(str(qty))

        def _op():
            ok, resp = self.disp.trigger_dispense(bid, quantity=qty)
            if ok:
                return True, f"Dispense accepted for board {bid}: {resp}", resp
            return False, f"Dispense failed for board {bid}: {resp}", resp

        self._start_manual_disp_op(
            f"Dispense board {bid} x{qty}", f"Sending DISPENSE_{bid}_{qty}...", _op
        )

    def _manual_disp_status(self):
        if not self._manual_disp_ready():
            return
        bid = self._manual_board_id()

        def _op():
            ok, state, raw = self.disp.get_dispenser_status(bid)
            if ok:
                return True, f"Board {bid} status: {state} ({raw})", raw
            return False, f"Board {bid} status failed: {raw}", raw

        self._start_manual_disp_op(f"STATUS_D{bid}", f"Reading STATUS_D{bid}...", _op)

    def _manual_disp_reset(self):
        if not self._manual_disp_ready():
            return
        bid = self._manual_board_id()

        def _op():
            ok, resp = self.disp.reset_dispenser(bid)
            if ok:
                return True, f"Board {bid} reset: {resp}", resp
            return False, f"Reset failed for board {bid}: {resp}", resp

        self._start_manual_disp_op(f"RESET_D{bid}", f"Sending RESET_D{bid}...", _op)

    def _manual_disp_led(self):
        if not self._manual_disp_ready():
            return
        bid = self._manual_board_id()
        color = (self.combo_manual_led.get() or "NORMAL").upper()

        def _op():
            ok, resp = self.disp.set_led(bid, color)
            if ok:
                return True, f"Board {bid} LED set to {color}: {resp}", resp
            return False, f"LED command failed for board {bid}: {resp}", resp

        self._start_manual_disp_op(
            f"SET_LED board {bid} {color}", f"Setting board {bid} LED to {color}...", _op
        )

    def _on_jobs_wheel(self, event):
        self.jobs_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    # ── Connection Handling ─────────────────────────────────────────────────
    def refresh_ports(self):
        conv_ports = ConveyorController.get_available_ports()
        self._fill_port_combo(self.combo_conv_port, conv_ports)
        disp_ports = RS485BusController.get_available_ports()
        self._fill_port_combo(self.combo_disp_port, disp_ports)

    @staticmethod
    def _fill_port_combo(combo: ttk.Combobox, ports):
        current = combo.get()
        values = [f"{p[0]} - {p[1]}" for p in ports]
        combo["values"] = values
        if current in values:
            combo.set(current)
        elif values:
            usb_idx = next((i for i, s in enumerate(values) if "USB" in s.upper()), 0)
            combo.current(usb_idx)
        else:
            combo.set("")

    @staticmethod
    def _selected_port(combo: ttk.Combobox) -> str:
        selected = combo.get().strip()
        if not selected:
            return ""
        return selected.split(" - ", 1)[0].strip()

    def toggle_conveyor(self):
        if self.conv_connecting:
            return
        if self.conv.is_connected():
            self.manual_conv_stop.set()
            self.conv.disconnect()
            self._update_conv_status(False)
            self._refresh_control_states()
            return

        port = self._selected_port(self.combo_conv_port)
        if not port:
            messagebox.showwarning("No Port", "Please select the Arduino Mega COM port first.")
            return

        self.conv_connecting = True
        self.btn_conv_connect.configure(state=tk.DISABLED)
        self.lbl_conv_status.configure(text="● Connecting...", foreground="#e65100")
        self._refresh_control_states()

        def _worker():
            ok = self.conv.connect(port=port, baudrate=115200)
            ping_line = ""
            if ok:
                p_ok, ping_line = self.conv.query(
                    "PING", expected_prefixes=("PONG",), timeout=1.0, retries=3
                )
                if not p_ok:
                    self._queue_log(f"Conveyor PING warning: {ping_line}", "WARN")
            self.ui_queue.put(("conv_conn_done", ok, port, ping_line))

        threading.Thread(target=_worker, daemon=True).start()

    def toggle_dispenser(self):
        if self.disp_connecting:
            return
        if self.disp.is_connected():
            self.disp.disconnect()
            self._update_disp_status(False)
            self._refresh_control_states()
            return

        port = self._selected_port(self.combo_disp_port)
        if not port:
            messagebox.showwarning("No Port", "Please select the RS-485 adapter COM port first.")
            return

        self.disp_connecting = True
        self.btn_disp_connect.configure(state=tk.DISABLED)
        self.lbl_disp_status.configure(text="● Connecting...", foreground="#e65100")
        self._refresh_control_states()

        def _worker():
            ok = self.disp.connect(port=port, baudrate=9600)
            self.ui_queue.put(("disp_conn_done", ok, port))

        threading.Thread(target=_worker, daemon=True).start()

    def _update_conv_status(self, connected: bool, port: str = ""):
        self.conv_connecting = False
        self.btn_conv_connect.configure(state=tk.NORMAL, text="Disconnect" if connected else "Connect")
        if connected:
            self.lbl_conv_status.configure(
                text=f"● Connected ({port})", foreground="#2e7d32"
            )
        else:
            self.lbl_conv_status.configure(text="● Disconnected", foreground="#d9534f")
        if hasattr(self, "lbl_manual_conv_status") and not self.manual_conv_busy:
            if connected:
                self._set_manual_conv_status(
                    "Connected. Ready for manual control.", "#1b5e20"
                )
            else:
                self._set_manual_conv_status("Conveyor not connected.", "#777")

    def _update_disp_status(self, connected: bool, port: str = ""):
        self.disp_connecting = False
        self.btn_disp_connect.configure(state=tk.NORMAL, text="Disconnect" if connected else "Connect")
        if connected:
            self.lbl_disp_status.configure(
                text=f"● Connected ({port})", foreground="#2e7d32"
            )
        else:
            self.lbl_disp_status.configure(text="● Disconnected", foreground="#d9534f")
        if hasattr(self, "lbl_manual_disp_status") and not self.manual_disp_busy:
            if connected:
                self._set_manual_disp_status(
                    "Connected. Ready for manual control.", "#1b5e20"
                )
            else:
                self._set_manual_disp_status("Dispenser bus not connected.", "#777")

    # ── Ping All Boards ─────────────────────────────────────────────────────
    def _set_ping_preset(self, start: int, end: int):
        self.spn_ping_from.set(start)
        self.spn_ping_to.set(end)

    def start_ping_all(self):
        if self.seq_running or self.ping_running:
            return
        if not self.disp.is_connected():
            messagebox.showwarning("Not Connected", "Connect the Dispenser RS-485 adapter first.")
            return
        try:
            start = int(self.spn_ping_from.get())
            end = int(self.spn_ping_to.get())
        except ValueError:
            messagebox.showerror("Invalid Range", "Please enter valid board ID range.")
            return
        if start > end:
            start, end = end, start
        start = max(1, min(88, start))
        end = max(1, min(88, end))

        ids = list(range(start, end + 1))
        self.ping_stop.clear()
        self.ping_running = True
        self.ping_counter_total = len(ids)
        self.ping_counter_done = 0
        self.lbl_ping_status.configure(text=f"Pinging {len(ids)} board(s)...")

        for bid in ids:
            self.board_online[bid] = False
            self.board_states[bid] = "pinging"
        self._schedule_boards_redraw()

        self._refresh_control_states()

        def _worker():
            passed = 0
            failed = 0
            for idx, bid in enumerate(ids, start=1):
                if self.ping_stop.is_set():
                    break
                self.ui_queue.put(("ping_progress", bid, idx, len(ids)))
                with self.disp_lock:
                    res = self.disp.ping_board(
                        bid, retries=2, timeout=0.45, stop_event=self.ping_stop
                    )
                if res.success:
                    passed += 1
                else:
                    failed += 1
                self.ui_queue.put(
                    ("board_result", bid, res.success, res.version or "OFFLINE", res.response_time_ms)
                )
            self.ui_queue.put(("ping_finished", len(ids), passed, failed, self.ping_stop.is_set()))

        threading.Thread(target=_worker, daemon=True).start()

    def stop_ping(self):
        if self.ping_running:
            self.ping_stop.set()
            self.lbl_ping_status.configure(text="Stopping ping scan...")

    def _on_board_click(self, bid: int):
        if self.seq_running:
            self._queue_log("Cannot change the queue while sequence is running.", "WARN")
            return
        if not self.board_online.get(bid, False):
            return
        existing = next((i for i, j in enumerate(self.jobs) if j["id"] == bid), None)
        if existing is not None:
            self._remove_job(existing)
            return
        try:
            qty = int(self.spn_default_qty.get())
        except ValueError:
            qty = 1
        self._add_job(bid, qty)

    # ── Sequence Jobs Management ────────────────────────────────────────────
    def _add_job(self, bid: int, qty: int):
        if self.seq_running:
            return
        if bid < 1 or bid > 255 or qty < 1 or qty > 999:
            messagebox.showerror("Invalid Input", "Dispenser ID must be 1-255 and quantity 1-999.")
            return
        if any(j["id"] == bid for j in self.jobs):
            self._queue_log(f"Dispenser {bid} is already in the sequence.", "WARN")
            return
        self.jobs.append(
            {
                "id": bid,
                "qty_var": tk.StringVar(value=str(qty)),
                "status_var": tk.StringVar(value="Queued"),
            }
        )
        self._queue_log(f"Added dispenser {bid} ({qty} pill(s)) to sequence.", "INFO")
        self._rebuild_jobs_ui()
        self._refresh_control_states()

    def _remove_job(self, index: int):
        if self.seq_running:
            return
        if 0 <= index < len(self.jobs):
            removed = self.jobs.pop(index)
            self._queue_log(f"Removed dispenser {removed['id']} from sequence.", "INFO")
            self._rebuild_jobs_ui()
            self._refresh_control_states()

    def _clear_jobs(self):
        if self.seq_running:
            return
        self.jobs.clear()
        self._rebuild_jobs_ui()
        self._refresh_control_states()

    def _rebuild_jobs_ui(self):
        if hasattr(self, "boards_canvas"):
            self._schedule_boards_redraw()
        for child in self.jobs_inner.winfo_children():
            child.destroy()
        self.job_status_labels = []
        self.job_row_widgets = []

        if not self.jobs:
            lbl = tk.Label(
                self.jobs_inner,
                text="No dispensers selected yet.\nPing boards and click a GREEN board, or use + Add.",
                font=("Segoe UI", 9, "italic"),
                fg="#777",
                bg="#fafafa",
                justify=tk.LEFT,
            )
            lbl.pack(anchor=tk.W, padx=6, pady=10)
            return

        for idx, job in enumerate(self.jobs):
            row = tk.Frame(self.jobs_inner, background="#fafafa")
            row.pack(fill=tk.X, padx=2, pady=2)

            tk.Label(
                row,
                text=f"{idx + 1}. Dispenser {job['id']}",
                font=("Segoe UI", 9, "bold"),
                width=17,
                anchor=tk.W,
                background="#fafafa",
            ).pack(side=tk.LEFT)

            tk.Label(row, text="Pills:", background="#fafafa").pack(side=tk.LEFT)
            spn = ttk.Spinbox(row, from_=1, to=999, width=5, textvariable=job["qty_var"])
            spn.pack(side=tk.LEFT, padx=(2, 6))
            if self.seq_running:
                spn.configure(state=tk.DISABLED)

            status_lbl = tk.Label(
                row,
                textvariable=job["status_var"],
                width=18,
                anchor=tk.W,
                foreground=self._status_color(job["status_var"].get()),
                background="#fafafa",
            )
            status_lbl.pack(side=tk.LEFT, padx=(0, 4))

            btn_rm = ttk.Button(row, text="Remove", width=7, command=lambda i=idx: self._remove_job(i))
            btn_rm.pack(side=tk.RIGHT)
            if self.seq_running:
                btn_rm.configure(state=tk.DISABLED)

            self.job_status_labels.append(status_lbl)
            self.job_row_widgets.append({"row": row, "spinbox": spn, "remove_btn": btn_rm})

    @staticmethod
    def _status_color(status: str) -> str:
        s = status.upper()
        if "DONE" in s:
            return "#1b5e20"
        if "FAIL" in s or "ERROR" in s:
            return "#b71c1c"
        if "STOP" in s:
            return "#e65100"
        if "BUSY" in s or "DISPENS" in s or "WAIT" in s:
            return "#0d47a1"
        return "#555555"

    def _on_station_selected(self, _event=None):
        """Default the run servo to the selected station; can still be overridden."""
        try:
            station = int(self.combo_station.get())
        except (ValueError, AttributeError):
            station = 0
        if 1 <= station <= 4:
            self.param_vars["seq_servo"].set(str(station))
        self._update_smart_station_label()

    def _on_final_mode_changed(self, mode: str):
        self._update_destination_widgets()
        if mode in ("smart", "station"):
            self._sync_servo_to_station()
        self._update_smart_station_label()

    def _sync_servo_to_station(self):
        station = (self.combo_station.get() or "").strip()
        if station in ("1", "2", "3", "4") and "seq_servo" in self.param_vars:
            self.param_vars["seq_servo"].set(station)

    def _update_smart_station_label(self):
        if not hasattr(self, "lbl_smart_move"):
            return
        if self.final_mode_var.get() != "smart":
            self.lbl_smart_move.configure(text="")
            return
        try:
            station = int(self.combo_station.get())
        except (ValueError, AttributeError):
            station = 1
        if station < 1 or station > 4:
            station = 1
        raw = self.param_vars[f"station{station}_carriers"].get().strip()
        try:
            carriers = max(1, min(255, int(float(raw))))
        except ValueError:
            carriers = int(self.PARAM_DEFAULTS[f"station{station}_carriers"])
        source = (
            self.param_vars["smart_station_source"].get().strip().lower()
            if "smart_station_source" in self.param_vars
            else "home"
        )
        if source == "station":
            self.lbl_smart_move.configure(
                text=f"\u2192 STATION {station} \u00d7{carriers} "
                     f"(Station {station} sensor triggers)"
            )
        else:
            self.lbl_smart_move.configure(
                text=f"\u2192 MOVE {carriers} "
                     f"({carriers} HOME sensor triggers)"
            )

    def _update_destination_widgets(self):
        if self.final_mode_var.get() == "rotation":
            self.spn_carriers.configure(state=tk.NORMAL)
            self.combo_station.configure(state=tk.DISABLED)
        else:
            self.spn_carriers.configure(state=tk.DISABLED)
            self.combo_station.configure(state="readonly")
        self._update_smart_station_label()

    # ── Sequence Start / Stop ───────────────────────────────────────────────
    def _refresh_control_states(self):
        conv_ok = self.conv.is_connected() and not self.conv_connecting
        disp_ok = self.disp.is_connected() and not self.disp_connecting
        can_idle = (
            not self.seq_running
            and not self.ping_running
            and not self.conv_connecting
            and not self.disp_connecting
            and not self.manual_conv_busy
            and not self.manual_disp_busy
        )

        self.btn_conv_connect.configure(
            state=tk.NORMAL if not self.conv_connecting else tk.DISABLED
        )
        self.btn_disp_connect.configure(
            state=tk.NORMAL if not self.disp_connecting else tk.DISABLED
        )
        self.btn_ping.configure(state=tk.NORMAL if (disp_ok and can_idle) else tk.DISABLED)
        self.btn_ping_stop.configure(state=tk.NORMAL if self.ping_running else tk.DISABLED)
        self.btn_start.configure(
            state=tk.NORMAL if (conv_ok and disp_ok and self.jobs and can_idle) else tk.DISABLED
        )
        self.btn_stop.configure(state=tk.NORMAL if self.seq_running else tk.DISABLED)
        self.btn_clear_jobs.configure(state=tk.NORMAL if can_idle else tk.DISABLED)
        self.spn_default_qty.configure(state=tk.NORMAL if can_idle else tk.DISABLED)
        self.spn_speed.configure(state=tk.NORMAL if can_idle else tk.DISABLED)
        self.spn_pill_delay.configure(state=tk.NORMAL if can_idle else tk.DISABLED)
        if hasattr(self, "btn_apply_params"):
            self.btn_apply_params.configure(
                state=tk.NORMAL if (conv_ok and can_idle) else tk.DISABLED
            )
            self.btn_read_params.configure(
                state=tk.NORMAL
                if (conv_ok and not self.seq_running and not self.manual_conv_busy)
                else tk.DISABLED
            )
            self.btn_reset_params.configure(state=tk.NORMAL if can_idle else tk.DISABLED)

        if hasattr(self, "btn_manual_home"):
            no_run = not self.seq_running and not self.ping_running
            conv_manual_ok = conv_ok and no_run and not self.manual_conv_busy
            disp_manual_ok = disp_ok and no_run and not self.manual_disp_busy
            conv_state = tk.NORMAL if conv_manual_ok else tk.DISABLED
            for widget in (
                self.btn_manual_home,
                self.btn_manual_left,
                self.btn_manual_right,
                self.btn_manual_move,
                self.spn_manual_move,
                self.btn_manual_station,
                self.spn_manual_speed,
                self.btn_manual_speed,
                self.btn_manual_read_status,
            ):
                widget.configure(state=conv_state)
            self.combo_manual_station.configure(
                state="readonly" if conv_manual_ok else tk.DISABLED
            )
            self.btn_manual_stop.configure(
                state=tk.NORMAL if (conv_ok and no_run) else tk.DISABLED
            )
            for idx in range(4):
                self.servo_open_spinboxes[idx].configure(state=conv_state)
                self.servo_close_spinboxes[idx].configure(state=conv_state)
                self.servo_open_buttons[idx].configure(state=conv_state)
                self.servo_close_buttons[idx].configure(state=conv_state)
                self.servo_spinboxes[idx].configure(state=conv_state)
                self.servo_set_buttons[idx].configure(state=conv_state)

            if hasattr(self, "chk_seq_servo"):
                servo_run_idle = not self.seq_running and not self.ping_running
                self.chk_seq_servo.configure(
                    state=tk.NORMAL if servo_run_idle else tk.DISABLED
                )
                servo_run_enabled = (
                    str(self.param_vars["seq_servo_enabled"].get()).strip() == "1"
                )
                self.combo_seq_servo.configure(
                    state="readonly" if (servo_run_idle and servo_run_enabled) else tk.DISABLED
                )

            disp_state = tk.NORMAL if disp_manual_ok else tk.DISABLED
            for widget in (
                self.spn_manual_id,
                self.spn_manual_qty,
                self.btn_manual_ping,
                self.btn_manual_dispense,
                self.btn_manual_status,
                self.btn_manual_reset,
                self.btn_manual_led,
            ):
                widget.configure(state=disp_state)
            self.combo_manual_led.configure(
                state="readonly" if disp_manual_ok else tk.DISABLED
            )

        if can_idle:
            self._update_destination_widgets()

    def start_sequence(self):
        if self.seq_running:
            return
        if not self.conv.is_connected():
            messagebox.showwarning("Not Connected", "Connect the Conveyor (Arduino Mega) first.")
            return
        if not self.disp.is_connected():
            messagebox.showwarning("Not Connected", "Connect the Dispenser RS-485 adapter first.")
            return
        if not self.jobs:
            messagebox.showwarning("No Dispensers", "Add at least one dispenser to the sequence.")
            return

        snapshot: List[DispenseJob] = []
        for job in self.jobs:
            try:
                qty = int(job["qty_var"].get())
            except ValueError:
                messagebox.showerror("Invalid Quantity", f"Invalid quantity for dispenser {job['id']}.")
                return
            if qty < 1 or qty > 999:
                messagebox.showerror("Invalid Quantity", "Quantity must be 1-999.")
                return
            snapshot.append(DispenseJob(dispenser_id=job["id"], quantity=qty))

        try:
            carriers = int(self.spn_carriers.get())
            station = int(self.combo_station.get())
            speed = int(self.spn_speed.get())
        except ValueError:
            messagebox.showerror("Invalid Settings", "Check carriers, station and speed values.")
            return
        if carriers < 1 or carriers > 255:
            messagebox.showerror("Invalid Carriers", "Carriers must be 1-255.")
            return
        if station < 1 or station > 4:
            messagebox.showerror("Invalid Station", "Station must be 1-4.")
            return
        if speed < 1 or speed > 255:
            messagebox.showerror("Invalid Speed", "Speed PWM must be 1-255.")
            return

        servo_enabled = str(self.param_vars["seq_servo_enabled"].get()).strip() == "1"
        servo_num: Optional[int] = None
        servo_open_angle: Optional[int] = None
        servo_close_angle: Optional[int] = None
        if servo_enabled:
            servo_num = self._param_int("seq_servo", 1, 4)
            servo_open_angle = self._param_int(f"servo{servo_num}_open_deg", 0, 180)
            servo_close_angle = self._param_int(f"servo{servo_num}_close_deg", 0, 180)
            self._queue_log(
                f"Sequence servo enabled: Servo/Station {servo_num} "
                f"open {servo_open_angle}° before conveyor moves, close {servo_close_angle}° after final move.",
                "INFO",
            )

        station_move_carriers = [
            self._param_int(f"station{i}_carriers", 1, 255)
            for i in range(1, 5)
        ]
        smart_station_source = (
            self.param_vars["smart_station_source"].get().strip().lower()
            if "smart_station_source" in self.param_vars
            else "home"
        )
        if smart_station_source not in ("home", "station"):
            smart_station_source = "home"
            self.param_vars["smart_station_source"].set("home")

        timing = {
            "home_settle_delay": self._param_float("home_settle_s", 0.0, 30.0),
            "dispense_done_delay": self._param_float("dispense_done_s", 0.0, 30.0),
            "carrier_settle_delay": self._param_float("carrier_settle_s", 0.0, 30.0),
            "final_settle_delay": self._param_float("final_settle_s", 0.0, 30.0),
            "servo_settle_delay": self._param_float("servo_settle_s", 0.0, 30.0),
            "status_poll_interval": self._param_float("status_poll_s", 0.1, 10.0),
            "dispense_turnaround_delay": self._param_float("dispense_turnaround_s", 0.0, 2.0),
            "motion_timeout": self._param_float("motion_timeout_s", 5.0, 600.0),
            "ping_retries": self._param_int("ping_retries", 0, 10),
            "ping_timeout": self._param_float("ping_timeout_s", 0.1, 5.0),
            "servo_num": servo_num,
            "servo_open_angle": servo_open_angle,
            "servo_close_angle": servo_close_angle,
            "station_move_carriers": station_move_carriers,
            "smart_station_source": smart_station_source,
        }
        self._save_parameters()
        final_mode = self.final_mode_var.get()
        if final_mode == "smart":
            count = station_move_carriers[station - 1]
            if smart_station_source == "station":
                self._queue_log(
                    f"Final destination: Smart Station {station} via Station {station} "
                    f"sensor (STATION {station} {count} = {count} trigger(s)).",
                    "INFO",
                )
            else:
                self._queue_log(
                    f"Final destination: Smart Station {station} via HOME sensor "
                    f"(MOVE {count} = {count} trigger(s)).",
                    "INFO",
                )
        elif final_mode == "rotation":
            self._queue_log(
                f"Final destination: Full loop ({carriers} carriers).",
                "INFO",
            )
        else:
            self._queue_log(
                f"Final destination: Station {station} sensor.",
                "INFO",
            )
        firmware_commands = self._firmware_parameter_commands()

        for job in self.jobs:
            job["status_var"].set("Queued")
        self._rebuild_jobs_ui()

        self.seq_stop.clear()
        self.seq_running = True
        self._refresh_control_states()
        self.prog_bar.configure(mode="indeterminate")
        self.prog_bar.start(12)
        self.lbl_stage.configure(text="Starting sequence...")

        def _emit(event: str, **payload):
            if event == "log":
                self._queue_log(payload.get("message", ""), payload.get("level", "INFO"))
            elif event == "stage":
                self.ui_queue.put(("stage", payload.get("text", "")))
            elif event == "job_status":
                self.ui_queue.put(
                    ("job_status", payload.get("index"), payload.get("text", ""), payload.get("tag", ""))
                )

        def _worker():
            failures = self._push_firmware_parameters(
                stop_event=self.seq_stop, commands=firmware_commands
            )
            if failures:
                self._queue_log(
                    f"Continuing with {len(failures)} firmware setting(s) not applied. "
                    "Flash the updated station_test_4_conveyor_dispenser firmware for all parameters.",
                    "WARN",
                )
            ok = run_sequence(
                conveyor=self.conv,
                dispenser=self.disp,
                dispenser_lock=self.disp_lock,
                jobs=snapshot,
                final_mode=final_mode,
                station=station,
                carriers=carriers,
                speed=speed,
                stop_event=self.seq_stop,
                emit=_emit,
                **timing,
            )
            self.ui_queue.put(("seq_finished", ok))

        threading.Thread(target=_worker, daemon=True).start()

    def stop_sequence(self):
        if self.seq_running:
            self.seq_stop.set()
            self.lbl_stage.configure(text="Stopping sequence...")
            self._queue_log("Stop requested by operator.", "WARN")

    def emergency_stop(self):
        self.seq_stop.set()
        self.ping_stop.set()
        self.manual_conv_stop.set()
        if self.jog_active is not None:
            self.manual_jog_release.set()
        self._queue_log("EMERGENCY STOP activated: stopping conveyor and resetting dispensers.", "ERROR")

        board_ids = sorted(
            {j["id"] for j in self.jobs}
            | {bid for bid, online in self.board_online.items() if online}
            | {self._manual_board_id()}
        )

        def _worker():
            try:
                if self.conv.is_connected():
                    self.conv.send_stop()
            except Exception as ex:
                self._queue_log(f"Conveyor STOP error: {ex}", "ERROR")

            if self.disp.is_connected():
                for bid in board_ids:
                    try:
                        with self.disp_lock:
                            self.disp.reset_dispenser(bid)
                    except Exception as ex:
                        self._queue_log(f"RESET_D{bid} error: {ex}", "ERROR")
            self._queue_log("EMERGENCY STOP sequence sent.", "WARN")

        threading.Thread(target=_worker, daemon=True).start()

    # ── Queue Processing ────────────────────────────────────────────────────
    def _queue_log(self, message: str, level: str = "INFO"):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.log_queue.put((ts, level.upper(), message))

    def _process_queues(self):
        while not self.log_queue.empty():
            ts, level, msg = self.log_queue.get_nowait()
            self._append_log_view(ts, level, msg)

        while not self.ui_queue.empty():
            msg_type, *args = self.ui_queue.get_nowait()

            if msg_type == "conv_conn_done":
                ok, port, ping_line = args
                self._update_conv_status(ok, port)
                if ok:
                    self._queue_log(
                        f"Conveyor connected on {port}. {ping_line}".strip(), "PASS"
                    )
                    self.lbl_status_msg.configure(text=f"Conveyor connected ({port}).")
                else:
                    self._queue_log(f"Failed to connect conveyor on {port}.", "FAIL")
                    messagebox.showerror("Conveyor Connection Failed", f"Could not open {port}.")
                self._refresh_control_states()

            elif msg_type == "disp_conn_done":
                ok, port = args
                self._update_disp_status(ok, port)
                if ok:
                    self._queue_log(f"Dispenser RS-485 connected on {port}.", "PASS")
                    self.lbl_status_msg.configure(text=f"Dispenser bus connected ({port}).")
                else:
                    self._queue_log(f"Failed to connect dispenser bus on {port}.", "FAIL")
                    messagebox.showerror("Dispenser Connection Failed", f"Could not open {port}.")
                self._refresh_control_states()

            elif msg_type == "params_applied":
                failures = args[0]
                if failures:
                    self.lbl_param_status.configure(
                        text=f"{len(failures)} setting(s) failed. See log.", foreground="#b71c1c"
                    )
                    self._queue_log(
                        "Firmware parameter apply failed: " + "; ".join(failures), "ERROR"
                    )
                else:
                    self.lbl_param_status.configure(
                        text="All firmware parameters applied.", foreground="#1b5e20"
                    )
                    self._queue_log("All firmware parameters applied to conveyor.", "PASS")
                self._refresh_control_states()

            elif msg_type == "params_read":
                ok, data = args
                if ok:
                    status_map = {
                        "SPEED": "speed_pwm",
                        "CARRIERS": "full_rotation_carriers",
                        "ACCEL": "accel",
                        "DECEL": "decel",
                        "FAST_DECEL": "fast_decel",
                        "RAMP_MS": "ramp_ms",
                        "EDGE_MS": "edge_debounce_ms",
                        "TIMEOUT_MS": "sensor_timeout_ms",
                        "LONG_MS": "long_press_ms",
                        "SERVO_IDLE": "servo_idle_deg",
                        "SERVO_TOGGLE": "servo_toggle_deg",
                    }
                    for status_key, param_key in status_map.items():
                        if status_key in data:
                            self.param_vars[param_key].set(data[status_key])
                    self._save_parameters()
                    self.lbl_param_status.configure(
                        text="Firmware parameters read successfully.", foreground="#1b5e20"
                    )
                    self._queue_log("Firmware parameters read from conveyor.", "PASS")
                else:
                    self.lbl_param_status.configure(
                        text="Could not read parameters from Arduino.", foreground="#b71c1c"
                    )
                    self._queue_log("Failed to read firmware parameters (STATUS timeout).", "WARN")
                self._refresh_control_states()

            elif msg_type == "manual_jog_done":
                direction, ok, resp = args
                self.jog_active = None
                self.manual_jog_release.clear()
                self.manual_conv_busy = False
                if ok:
                    self._set_manual_conv_status(
                        f"Jog {direction} stopped ({resp}).", "#1b5e20"
                    )
                    self._queue_log(f"Manual jog {direction} stopped.", "PASS")
                else:
                    self._set_manual_conv_status(
                        f"Jog {direction} failed: {resp}", "#b71c1c"
                    )
                    self._queue_log(f"Manual jog {direction} failed: {resp}", "ERROR")
                self._refresh_control_states()

            elif msg_type == "manual_conv_done":
                cmd, ok, resp = args
                self.manual_conv_busy = False
                if ok:
                    self._set_manual_conv_status(f"{cmd}: done ({resp})", "#1b5e20")
                    self._queue_log(f"Manual {cmd} completed.", "PASS")
                elif "stop" in str(resp).lower():
                    self._set_manual_conv_status(f"{cmd}: {resp}", "#e65100")
                    self._queue_log(f"Manual {cmd} stopped: {resp}", "WARN")
                else:
                    self._set_manual_conv_status(f"{cmd}: {resp}", "#b71c1c")
                    self._queue_log(f"Manual {cmd} failed: {resp}", "ERROR")
                self._refresh_control_states()

            elif msg_type == "manual_conv_status":
                ok, data = args
                self.manual_conv_busy = False
                if ok:
                    state = data.get("STATE", "?")
                    home = data.get("HOME", "---")
                    stations = " ".join(
                        f"ST{i}={data.get(f'ST{i}', '---')}" for i in range(1, 5)
                    )
                    pwm = data.get("PWM", "?")
                    speed = data.get("SPEED", "?")
                    target = data.get("TARGET", "?")
                    self._set_manual_conv_status(
                        f"STATE={state} | HOME={home} | {stations} | "
                        f"PWM={pwm}/{speed} | TARGET={target}",
                        "#1b5e20",
                    )
                    self._queue_log("Conveyor STATUS read.", "PASS")
                else:
                    self._set_manual_conv_status(
                        "Failed to read conveyor STATUS (timeout or not connected).", "#b71c1c"
                    )
                    self._queue_log("Manual conveyor STATUS read failed.", "WARN")
                self._refresh_control_states()

            elif msg_type == "manual_servo_done":
                servo_num, angle, ok, resp = args[:4]
                action = args[4] if len(args) > 4 else "set"
                self.manual_conv_busy = False
                if ok:
                    self._set_manual_conv_status(
                        f"Servo {servo_num} {action} at {angle}° ({resp})", "#1b5e20"
                    )
                    self._queue_log(f"Servo {servo_num} {action} at {angle} deg.", "PASS")
                else:
                    self._set_manual_conv_status(
                        f"Servo {servo_num} {action} failed: {resp}", "#b71c1c"
                    )
                    self._queue_log(
                        f"Manual servo {servo_num} {action} failed: {resp}", "ERROR"
                    )
                self._refresh_control_states()

            elif msg_type == "manual_disp_done":
                action, ok, message, raw = args
                self.manual_disp_busy = False
                self._set_manual_disp_status(message, "#1b5e20" if ok else "#b71c1c")
                self._queue_log(
                    f"Manual {action}: {'OK' if ok else 'FAIL'} - {message}",
                    "PASS" if ok else "WARN",
                )
                self._refresh_control_states()

            elif msg_type == "ping_progress":
                bid, idx, total = args
                self.ping_counter_total = total
                self.ping_counter_done = idx - 1
                self.lbl_ping_status.configure(text=f"Pinging dispenser {bid} ... ({idx}/{total})")

            elif msg_type == "board_result":
                bid, success, version, latency_ms = args
                self.board_online[bid] = success
                self.board_states[bid] = "online" if success else "offline"
                self._schedule_boards_redraw()
                self.lbl_ping_status.configure(
                    text=f"Board {bid}: {'ONLINE' if success else 'OFFLINE'}"
                    + (f" (v{version}, {latency_ms:.0f}ms)" if success else "")
                )

            elif msg_type == "ping_finished":
                total, passed, failed, stopped = args
                self.ping_running = False
                self.lbl_ping_status.configure(
                    text=(
                        f"Ping {'stopped' if stopped else 'complete'}: "
                        f"{passed} online, {failed} offline. Click green boards to add/remove in queue."
                    )
                )
                self._queue_log(
                    f"Ping scan {'stopped' if stopped else 'finished'}: {passed} online, {failed} offline.",
                    "PASS" if passed else "WARN",
                )
                self._refresh_control_states()

            elif msg_type == "log":
                msg, level = args
                self._queue_log(msg, level)

            elif msg_type == "stage":
                self.lbl_stage.configure(text=args[0])
                self.lbl_status_msg.configure(text=args[0])

            elif msg_type == "job_status":
                index, text, tag = args
                if 0 <= index < len(self.jobs):
                    job = self.jobs[index]
                    job["status_var"].set(text)
                    if index < len(self.job_status_labels):
                        self.job_status_labels[index].configure(
                            foreground=self._status_color(text)
                        )

            elif msg_type == "seq_finished":
                ok = args[0]
                self.seq_running = False
                self.prog_bar.stop()
                self.prog_bar.configure(mode="determinate", value=100 if ok else 0)
                if ok:
                    self.lbl_stage.configure(text="Sequence complete.")
                    self.lbl_status_msg.configure(text="Sequence complete.")
                else:
                    if not self.seq_stop.is_set():
                        self.lbl_stage.configure(text="Sequence failed. Check log for details.")
                        self.lbl_status_msg.configure(text="Sequence failed.")
                    else:
                        self.lbl_status_msg.configure(text="Sequence stopped.")
                self._refresh_control_states()

        self.after(50, self._process_queues)

    def _append_log_view(self, ts: str, level: str, msg: str):
        tag = level.upper() if level.upper() in ("TX", "RX", "PASS", "FAIL", "RETRY", "INFO", "WARN", "ERROR") else "INFO"
        self.txt_log.insert(tk.END, f"[{ts}] ", "TIME")
        self.txt_log.insert(tk.END, f"[{level:<5}] {msg}\n", tag)
        if self.chk_autoscroll.get():
            self.txt_log.see(tk.END)
        self._print_terminal(ts, level, msg)

    def _print_terminal(self, ts: str, level: str, msg: str):
        try:
            if sys.stdout is not None:
                tag = level.upper() if level.upper() in COLOR_MAP else "INFO"
                if HAS_COLOR and COLOR_MAP.get(tag):
                    sys.stdout.write(f"[{ts}] [{COLOR_MAP[tag]}{level:<5}{Style.RESET_ALL}] {msg}\n")
                else:
                    sys.stdout.write(f"[{ts}] [{level:<5}] {msg}\n")
                sys.stdout.flush()
        except Exception:
            pass

    def _clear_log(self):
        self.txt_log.delete("1.0", tk.END)

    def _update_clock(self):
        self.lbl_clock.configure(text=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self.after(1000, self._update_clock)

    def _on_close(self):
        self._save_parameters()
        self.seq_stop.set()
        self.ping_stop.set()
        self.manual_jog_release.set()
        try:
            if self.conv.is_connected():
                self.conv.send_stop()
        except Exception:
            pass
        try:
            self.conv.disconnect()
        except Exception:
            pass
        try:
            self.disp.disconnect()
        except Exception:
            pass
        self.destroy()


def main():
    try:
        if sys.stdout is not None:
            print("=" * 68, flush=True)
            print("  Medicine Packing Machine - Conveyor + Dispenser Control UI", flush=True)
            print("  Live terminal logging active:", flush=True)
            print("=" * 68, flush=True)
        app = MachineControlGUI()
        app.protocol("WM_DELETE_WINDOW", app._on_close)
        app.mainloop()
    except Exception:
        import traceback
        err = traceback.format_exc()
        try:
            messagebox.showerror("Fatal Error", f"Application encountered an error:\n\n{err}")
        except Exception:
            pass
        print(f"Error starting GUI: {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
