"""
ESP32 RS-485 Daisy-Chain Verification & Diagnostic Suite
Tests:
  1. Ping & Firmware Version Scan
  2. Multi-Color LED Visual Self-Check & Color Cycling
  3. Dispenser 5-Pill Dispense Verification with Live Polling & Manual Fail Override
"""

import sys
import os
import time
import queue
import threading
import csv
import re
from datetime import datetime
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from typing import List, Optional, Dict, Any

from dispenser_protocol import RS485BusController, PingResult
from unit_test_tab import UnitTestTab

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


def parse_id_range(range_str: str) -> List[int]:
    """Parse string ranges like '1-20', '1,2,5-10', or '1 2 3'."""
    ids = set()
    parts = range_str.replace(" ", ",").split(",")
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            sub = part.split("-")
            if len(sub) == 2 and sub[0].isdigit() and sub[1].isdigit():
                start, end = int(sub[0]), int(sub[1])
                if start <= end:
                    ids.update(range(start, end + 1))
                else:
                    ids.update(range(end, start + 1))
        elif part.isdigit():
            ids.add(int(part))
    return sorted(list(ids))


class DispenserTesterGUI(tk.Tk):
    def __init__(self):
        super().__init__()

        self.title("ESP32 Daisy-Chain Bus Tester & QA Suite")
        self.geometry("1160x760")
        self.minsize(980, 640)

        # Theme & Styling
        self.style = ttk.Style(self)
        try:
            self.style.theme_use("clam")
        except Exception:
            pass

        self._configure_styles()

        # Serial Controller & Thread Safety
        self.bus_lock = threading.Lock()
        self.bus = RS485BusController(
            baudrate=9600,
            log_callback=self._queue_log,
        )

        # Threading & Event Queues
        self.log_queue = queue.Queue()
        self.ui_update_queue = queue.Queue()
        self.worker_thread: Optional[threading.Thread] = None
        self.stop_requested = threading.Event()
        self.skip_dispense_requested = threading.Event()
        self.is_busy = False

        # LED Cycle thread control
        self.led_cycle_stop = threading.Event()

        # Bit-flip / Noise Tolerance setting (default: True)
        self.chk_bitflip_tolerance = tk.BooleanVar(value=True)
        self.bus.set_bitflip_tolerance(self.chk_bitflip_tolerance.get())

        # Build UI layout
        self._build_ui()

        # Periodic queue drain
        self.after(50, self._process_queues)

        # Populate serial ports on startup
        self.refresh_ports()
        self._print_terminal(
            datetime.now().strftime("%H:%M:%S.%f")[:-3],
            "INFO",
            "GUI window initialized and ready.",
        )

    def _configure_styles(self):
        self.style.configure("Treeview", font=("Segoe UI", 9), rowheight=26)
        self.style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        self.style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"))
        self.style.configure("Danger.TButton", font=("Segoe UI", 9, "bold"), foreground="#b71c1c")
        self.style.configure("Success.TButton", font=("Segoe UI", 9, "bold"), foreground="#1b5e20")
        self.style.configure("Warning.TButton", font=("Segoe UI", 9, "bold"), foreground="#e65100")
        self.style.configure("Status.TLabel", font=("Segoe UI", 10, "bold"))

    def _build_ui(self):
        # ── Top Connection Bar ───────────────────────────────────────────────
        top_frame = ttk.LabelFrame(self, text=" 🔌 Serial Connection (RS-485 Bus) ", padding=8)
        top_frame.pack(side=tk.TOP, fill=tk.X, padx=10, pady=4)

        ttk.Label(top_frame, text="COM Port:").pack(side=tk.LEFT, padx=(4, 4))
        self.port_combo = ttk.Combobox(top_frame, width=28, state="readonly")
        self.port_combo.pack(side=tk.LEFT, padx=(0, 6))

        btn_refresh = ttk.Button(top_frame, text="↻ Refresh", width=9, command=self.refresh_ports)
        btn_refresh.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top_frame, text="Baud:").pack(side=tk.LEFT, padx=(0, 4))
        self.baud_combo = ttk.Combobox(
            top_frame,
            values=["9600", "19200", "38400", "57600", "115200"],
            width=8,
            state="readonly",
        )
        self.baud_combo.set("9600")
        self.baud_combo.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top_frame, text="Ending:").pack(side=tk.LEFT, padx=(0, 4))
        self.combo_ending = ttk.Combobox(
            top_frame,
            values=["\\n (LF)", "\\r\\n (CRLF)", "\\r (CR)"],
            width=10,
            state="readonly",
        )
        self.combo_ending.set("\\n (LF)")
        self.combo_ending.pack(side=tk.LEFT, padx=(0, 12))

        self.btn_connect = ttk.Button(
            top_frame, text="Connect", width=11, style="Accent.TButton", command=self.toggle_connection
        )
        self.btn_connect.pack(side=tk.LEFT, padx=(0, 12))

        self.lbl_conn_status = ttk.Label(top_frame, text="● Disconnected", foreground="#d9534f", style="Status.TLabel")
        self.lbl_conn_status.pack(side=tk.LEFT, padx=(4, 10))

        # ── Main Horizontal Split ────────────────────────────────────────────
        main_paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        main_paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))

        # Left Shared Target Config Panel
        left_frame = ttk.Frame(main_paned, width=300, padding=4)
        main_paned.add(left_frame, weight=0)

        self._build_left_panel(left_frame)

        # Right Notebook with 5 Tabs
        right_frame = ttk.Frame(main_paned, padding=4)
        main_paned.add(right_frame, weight=1)

        self.notebook = ttk.Notebook(right_frame)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        # Tab 1: Ping & Range Verifier
        tab_ping = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab_ping, text=" 📡 1. Ping Scan ")
        self._build_ping_tab(tab_ping)

        # Tab 2: LED Color Self-Check Test
        tab_led = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab_led, text=" 💡 2. LED Color Test ")
        self._build_led_tab(tab_led)

        # Tab 3: Dispenser 5-Pill Test
        tab_dispense = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab_dispense, text=" 💊 3. Dispenser Test ")
        self._build_dispenser_tab(tab_dispense)

        # Tab 4: Live Serial Log
        tab_log = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab_log, text=" 📜 4. Live Bus Log ")
        self._build_log_tab(tab_log)

        # Tab 5: Raw Diagnostics & Helpers (Quick / Direct Commands)
        tab_diag = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab_diag, text=" 🛠 5. Quick / Direct Commands ")
        self._build_diag_tab(tab_diag)

        # Tab 6: Single-Board Unit Test (USB Flash ID 696 + Step-by-Step QC)
        self.tab_unit_test = UnitTestTab(
            self.notebook,
            bus=self.bus,
            bus_lock=self.bus_lock,
            status_callback=self._set_status_msg,
        )
        self.notebook.add(self.tab_unit_test, text=" 🧪 6. Unit Test ")

        # ── Bottom Status Bar ────────────────────────────────────────────────
        status_bar = ttk.Frame(self, relief=tk.SUNKEN, padding=(8, 3))
        status_bar.pack(side=tk.BOTTOM, fill=tk.X)
        self.lbl_status_msg = ttk.Label(status_bar, text="Ready. Connect to COM port.")
        self.lbl_status_msg.pack(side=tk.LEFT)
        self.lbl_time = ttk.Label(status_bar, text="")
        self.lbl_time.pack(side=tk.RIGHT)
        self._update_clock()

    # ── Left Shared Target Configuration ─────────────────────────────────────

    def _build_left_panel(self, parent):
        config_frame = ttk.LabelFrame(parent, text=" 🎯 Target ESP32 Boards ", padding=8)
        config_frame.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(config_frame, text="Quick Presets:").grid(row=0, column=0, columnspan=2, sticky=tk.W, pady=(0, 2))
        preset_frame = ttk.Frame(config_frame)
        preset_frame.grid(row=1, column=0, columnspan=2, sticky=tk.W, pady=(0, 6))

        presets = [
            ("1-22", 1, 22),
            ("23-44", 23, 44),
            ("45-66", 45, 66),
            ("67-88", 67, 88),
            ("1-88", 1, 88),
        ]
        for label, s, e in presets:
            ttk.Button(
                preset_frame,
                text=label,
                width=6,
                command=lambda start=s, end=e: self.set_range_preset(start, end),
            ).pack(side=tk.LEFT, padx=1)

        ttk.Label(config_frame, text="Start ID:").grid(row=2, column=0, sticky=tk.W, pady=2)
        self.ent_start_id = ttk.Spinbox(config_frame, from_=1, to=255, width=8)
        self.ent_start_id.set(1)
        self.ent_start_id.grid(row=2, column=1, sticky=tk.W, pady=2)

        ttk.Label(config_frame, text="End ID:").grid(row=3, column=0, sticky=tk.W, pady=2)
        self.ent_end_id = ttk.Spinbox(config_frame, from_=1, to=255, width=8)
        self.ent_end_id.set(22)
        self.ent_end_id.grid(row=3, column=1, sticky=tk.W, pady=2)

        ttk.Label(config_frame, text="Custom IDs:").grid(row=4, column=0, sticky=tk.W, pady=2)
        self.ent_custom_ids = ttk.Entry(config_frame, width=15)
        self.ent_custom_ids.grid(row=4, column=1, sticky=tk.W, pady=2)
        ttk.Label(config_frame, text="(e.g. 1-22, 23-44)", font=("Segoe UI", 8), foreground="#666").grid(
            row=5, column=1, sticky=tk.W, pady=(0, 4)
        )

        # Bus Timing Options
        timing_frame = ttk.LabelFrame(parent, text=" ⚙ RS-485 Timing ", padding=8)
        timing_frame.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(timing_frame, text="Max Retries:").grid(row=0, column=0, sticky=tk.W, pady=2)
        self.spn_retries = ttk.Spinbox(timing_frame, from_=1, to=10, width=8)
        self.spn_retries.set(3)
        self.spn_retries.grid(row=0, column=1, sticky=tk.W, pady=2)

        ttk.Label(timing_frame, text="Timeout (s):").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.spn_timeout = ttk.Spinbox(timing_frame, from_=0.1, to=5.0, increment=0.1, width=8)
        self.spn_timeout.set(0.4)
        self.spn_timeout.grid(row=1, column=1, sticky=tk.W, pady=2)

        ttk.Label(timing_frame, text="Inter-Delay (ms):").grid(row=2, column=0, sticky=tk.W, pady=2)
        self.spn_inter_delay = ttk.Spinbox(timing_frame, from_=10, to=1000, increment=10, width=8)
        self.spn_inter_delay.set(120)
        self.spn_inter_delay.grid(row=2, column=1, sticky=tk.W, pady=2)

        chk_bitflip = ttk.Checkbutton(
            timing_frame,
            text="Tolerate Bit-Flip / Noise (@BC)",
            variable=self.chk_bitflip_tolerance,
            command=self._on_toggle_bitflip_tolerance,
        )
        chk_bitflip.grid(row=3, column=0, columnspan=2, sticky=tk.W, pady=(4, 2))

        # Global Stop Button
        self.btn_global_stop = ttk.Button(
            parent,
            text="⏹ ABORT ALL RUNNING TESTS",
            style="Danger.TButton",
            state=tk.DISABLED,
            command=self.abort_all_operations,
        )
        self.btn_global_stop.pack(fill=tk.X, pady=(6, 4))

        # Overall Status / Progress Card
        prog_card = ttk.LabelFrame(parent, text=" 📊 Execution Status ", padding=8)
        prog_card.pack(fill=tk.BOTH, expand=True)

        self.prog_bar = ttk.Progressbar(prog_card, orient=tk.HORIZONTAL, mode="determinate")
        self.prog_bar.pack(fill=tk.X, pady=(0, 4))

        self.lbl_progress_text = ttk.Label(prog_card, text="Idle", font=("Segoe UI", 9))
        self.lbl_progress_text.pack(anchor=tk.W, pady=(0, 4))

        stat_grid = ttk.Frame(prog_card)
        stat_grid.pack(fill=tk.X, pady=2)
        ttk.Label(stat_grid, text="Targets:").grid(row=0, column=0, sticky=tk.W)
        self.lbl_stat_total = ttk.Label(stat_grid, text="0", font=("Segoe UI", 9, "bold"))
        self.lbl_stat_total.grid(row=0, column=1, sticky=tk.W, padx=4)

        ttk.Label(stat_grid, text="Passed:").grid(row=1, column=0, sticky=tk.W)
        self.lbl_stat_pass = ttk.Label(stat_grid, text="0", font=("Segoe UI", 9, "bold"), foreground="#28a745")
        self.lbl_stat_pass.grid(row=1, column=1, sticky=tk.W, padx=4)

        ttk.Label(stat_grid, text="Failed:").grid(row=2, column=0, sticky=tk.W)
        self.lbl_stat_fail = ttk.Label(stat_grid, text="0", font=("Segoe UI", 9, "bold"), foreground="#dc3545")
        self.lbl_stat_fail.grid(row=2, column=1, sticky=tk.W, padx=4)

    # ── TAB 1: Ping Scan ─────────────────────────────────────────────────────

    def _build_ping_tab(self, parent):
        top_ctrl = ttk.Frame(parent)
        top_ctrl.pack(fill=tk.X, pady=(0, 6))

        self.btn_ping_scan = ttk.Button(
            top_ctrl, text="▶ Start Ping Scan (All Boards)", style="Accent.TButton", command=self.start_ping_scan
        )
        self.btn_ping_scan.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top_ctrl, text="Single ID:").pack(side=tk.LEFT, padx=(6, 2))
        self.ent_single_ping_id = ttk.Spinbox(top_ctrl, from_=1, to=255, width=5)
        self.ent_single_ping_id.set(1)
        self.ent_single_ping_id.pack(side=tk.LEFT, padx=(0, 4))
        self.btn_single_ping = ttk.Button(top_ctrl, text="Ping ID", command=self.ping_single_id)
        self.btn_single_ping.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(top_ctrl, text="Clear Grid", command=self.clear_ping_table).pack(side=tk.RIGHT, padx=2)
        ttk.Button(top_ctrl, text="Export CSV", command=lambda: self.export_tree_to_csv(self.tree_ping, "ping_results.csv")).pack(
            side=tk.RIGHT, padx=2
        )

        # Table
        table_container = ttk.Frame(parent)
        table_container.pack(fill=tk.BOTH, expand=True)

        columns = ("id", "status", "version", "latency", "attempts", "raw")
        self.tree_ping = ttk.Treeview(table_container, columns=columns, show="headings", selectmode="browse")

        self.tree_ping.heading("id", text="Board ID")
        self.tree_ping.heading("status", text="Status")
        self.tree_ping.heading("version", text="Firmware")
        self.tree_ping.heading("latency", text="Latency (ms)")
        self.tree_ping.heading("attempts", text="Attempts")
        self.tree_ping.heading("raw", text="Raw Bus Response")

        self.tree_ping.column("id", width=70, anchor=tk.CENTER)
        self.tree_ping.column("status", width=110, anchor=tk.CENTER)
        self.tree_ping.column("version", width=120, anchor=tk.CENTER)
        self.tree_ping.column("latency", width=90, anchor=tk.CENTER)
        self.tree_ping.column("attempts", width=80, anchor=tk.CENTER)
        self.tree_ping.column("raw", width=260, anchor=tk.W)

        self._apply_tree_tags(self.tree_ping)

        scrollbar_y = ttk.Scrollbar(table_container, orient=tk.VERTICAL, command=self.tree_ping.yview)
        self.tree_ping.configure(yscrollcommand=scrollbar_y.set)
        self.tree_ping.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar_y.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree_ping.bind("<Double-1>", lambda e: self.ping_single_id())

    # ── TAB 2: LED Color Self-Check Test ─────────────────────────────────────

    def _build_led_tab(self, parent):
        # Top banner with instructions
        banner = ttk.Label(
            parent,
            text="Visual Self-Check: Set all boards to each color, verify visually, and mark any failing boards.",
            font=("Segoe UI", 9, "italic"),
        )
        banner.pack(anchor=tk.W, pady=(0, 6))

        # Color Selector Buttons Bar
        palette_frame = ttk.LabelFrame(parent, text=" 🎨 Select & Apply Color (All Boards) ", padding=6)
        palette_frame.pack(fill=tk.X, pady=(0, 6))

        colors = [
            ("🔴 RED", "RED", "#ff4d4d"),
            ("🟢 GREEN", "GREEN", "#47d147"),
            ("🔵 BLUE", "BLUE", "#3399ff"),
            ("🟡 YELLOW", "YELLOW", "#e6b800"),
            ("🟠 ORANGE", "ORANGE", "#ff944d"),
            ("🟣 PURPLE", "PURPLE", "#c653c6"),
            ("⚪ WHITE", "WHITE", "#e6e6e6"),
            ("⚫ OFF", "OFF", "#cccccc"),
        ]

        btn_row = ttk.Frame(palette_frame)
        btn_row.pack(fill=tk.X, pady=2)

        for label, color_code, hex_bg in colors:
            btn = tk.Button(
                btn_row,
                text=label,
                font=("Segoe UI", 9, "bold"),
                relief=tk.RAISED,
                padx=6,
                pady=2,
                command=lambda c=color_code: self.apply_led_color_to_all(c),
            )
            btn.pack(side=tk.LEFT, padx=3)

        btn_normal = tk.Button(
            btn_row,
            text="🔄 NORMAL (Release)",
            font=("Segoe UI", 9, "bold"),
            relief=tk.RAISED,
            padx=6,
            pady=2,
            command=lambda: self.apply_led_color_to_all("NORMAL"),
        )
        btn_normal.pack(side=tk.LEFT, padx=8)

        # Color Cycle Automator
        cycle_box = ttk.Frame(palette_frame)
        cycle_box.pack(fill=tk.X, pady=(6, 2))

        ttk.Label(cycle_box, text="Cycle Pause (s):").pack(side=tk.LEFT, padx=(2, 4))
        self.spn_led_cycle_sec = ttk.Spinbox(cycle_box, from_=0.5, to=10.0, increment=0.5, width=5)
        self.spn_led_cycle_sec.set(1.5)
        self.spn_led_cycle_sec.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_led_cycle = ttk.Button(
            cycle_box,
            text="🔁 Start Auto-Cycle (All Colors)",
            style="Accent.TButton",
            command=self.start_led_auto_cycle,
        )
        self.btn_led_cycle.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_led_cycle_stop = ttk.Button(
            cycle_box, text="⏹ Stop Cycle", state=tk.DISABLED, command=self.stop_led_auto_cycle
        )
        self.btn_led_cycle_stop.pack(side=tk.LEFT, padx=(0, 10))

        # Action Buttons for Checklist
        action_bar = ttk.Frame(parent)
        action_bar.pack(fill=tk.X, pady=(0, 4))

        ttk.Button(action_bar, text="✔ Mark ALL as PASS", style="Success.TButton", command=self.mark_all_led_pass).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(action_bar, text="✘ Mark Selected as FAIL", style="Danger.TButton", command=self.mark_selected_led_fail).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(action_bar, text="✔ Mark Selected as PASS", command=self.mark_selected_led_pass).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Label(action_bar, text="(Hint: Double-click any row to toggle PASS / FAIL)", font=("Segoe UI", 8, "italic")).pack(
            side=tk.LEFT, padx=8
        )

        ttk.Button(action_bar, text="Clear Grid", command=self.clear_led_table).pack(
            side=tk.RIGHT, padx=2
        )
        ttk.Button(action_bar, text="Export CSV", command=lambda: self.export_tree_to_csv(self.tree_led, "led_inspection.csv")).pack(
            side=tk.RIGHT, padx=2
        )

        # LED Checklist TreeView
        led_container = ttk.Frame(parent)
        led_container.pack(fill=tk.BOTH, expand=True)

        cols = ("id", "active_color", "bus_ack", "inspection", "notes")
        self.tree_led = ttk.Treeview(led_container, columns=cols, show="headings", selectmode="browse")

        self.tree_led.heading("id", text="Board ID")
        self.tree_led.heading("active_color", text="Color Set")
        self.tree_led.heading("bus_ack", text="Bus ACK Reply")
        self.tree_led.heading("inspection", text="Visual Inspection")
        self.tree_led.heading("notes", text="Operator Notes")

        self.tree_led.column("id", width=80, anchor=tk.CENTER)
        self.tree_led.column("active_color", width=120, anchor=tk.CENTER)
        self.tree_led.column("bus_ack", width=200, anchor=tk.W)
        self.tree_led.column("inspection", width=140, anchor=tk.CENTER)
        self.tree_led.column("notes", width=250, anchor=tk.W)

        self._apply_tree_tags(self.tree_led)

        sb_led = ttk.Scrollbar(led_container, orient=tk.VERTICAL, command=self.tree_led.yview)
        self.tree_led.configure(yscrollcommand=sb_led.set)
        self.tree_led.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb_led.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree_led.bind("<Double-1>", self._on_led_double_click)

    # ── TAB 3: Dispenser Motor & Pill Test ────────────────────────────────────

    def _build_dispenser_tab(self, parent):
        # Row 1: Dispense Configuration & Emergency Stop
        config_bar = ttk.Frame(parent)
        config_bar.pack(fill=tk.X, pady=(0, 4))

        ttk.Label(config_bar, text="Pills to Dispense:").pack(side=tk.LEFT, padx=(0, 4))
        self.spn_dispense_qty = ttk.Spinbox(config_bar, from_=1, to=100, width=5)
        self.spn_dispense_qty.set(5)
        self.spn_dispense_qty.pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(config_bar, text="Target Board (Single):").pack(side=tk.LEFT, padx=(0, 4))
        self.spn_single_dispense_id = ttk.Spinbox(config_bar, from_=1, to=255, width=5)
        self.spn_single_dispense_id.set(1)
        self.spn_single_dispense_id.pack(side=tk.LEFT, padx=(0, 14))

        chk_bitflip_tab3 = ttk.Checkbutton(
            config_bar,
            text="Tolerate Bit-Flip Noise (@BC)",
            variable=self.chk_bitflip_tolerance,
            command=self._on_toggle_bitflip_tolerance,
        )
        chk_bitflip_tab3.pack(side=tk.LEFT, padx=(0, 14))

        self.btn_reset_dispenser = ttk.Button(
            config_bar,
            text="⏹ Emergency Stop All (RESET_D)",
            style="Danger.TButton",
            command=self.reset_all_dispensers,
        )
        self.btn_reset_dispenser.pack(side=tk.RIGHT, padx=(0, 4))

        # Row 2: Test Execution Actions (Start Sequence, Start 1-Board, Skip, Stop)
        action_bar = ttk.Frame(parent)
        action_bar.pack(fill=tk.X, pady=(0, 6))

        self.btn_start_dispense = ttk.Button(
            action_bar,
            text="▶ Start Sequence Test",
            style="Accent.TButton",
            command=self.start_dispenser_test_all,
        )
        self.btn_start_dispense.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_single_dispense = ttk.Button(
            action_bar,
            text="▶ Start 1-Board Test",
            style="Success.TButton",
            command=self.start_dispenser_test_single,
        )
        self.btn_single_dispense.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_skip_dispense = ttk.Button(
            action_bar,
            text="⏭ Skip Current Board",
            style="Warning.TButton",
            state=tk.DISABLED,
            command=self.skip_current_dispenser,
        )
        self.btn_skip_dispense.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_stop_dispense = ttk.Button(
            action_bar,
            text="⏹ Stop Test",
            state=tk.DISABLED,
            command=self.stop_dispenser_polling,
        )
        self.btn_stop_dispense.pack(side=tk.LEFT, padx=(0, 8))

        # Row 3: Manual Operator Override Bar & Export
        override_bar = ttk.Frame(parent)
        override_bar.pack(fill=tk.X, pady=(0, 4))

        ttk.Label(override_bar, text="Operator Action for Selected Board:", font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(
            override_bar,
            text="✘ Mark Selected FAIL",
            style="Danger.TButton",
            command=self.mark_selected_dispense_fail,
        ).pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(
            override_bar,
            text="✔ Mark Selected PASS",
            style="Success.TButton",
            command=self.mark_selected_dispense_pass,
        ).pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(
            override_bar,
            text="Reset Selected (RESET_D)",
            command=self.reset_selected_dispenser,
        ).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(
            override_bar,
            text="Clear Grid",
            command=self.clear_dispense_table,
        ).pack(side=tk.RIGHT, padx=2)

        ttk.Button(
            override_bar,
            text="Export CSV",
            command=lambda: self.export_tree_to_csv(self.tree_dispense, "dispense_results.csv"),
        ).pack(side=tk.RIGHT, padx=2)

        # Dispenser Table
        disp_container = ttk.Frame(parent)
        disp_container.pack(fill=tk.BOTH, expand=True)

        cols = ("id", "trigger_ack", "job_state", "status", "elapsed", "notes")
        self.tree_dispense = ttk.Treeview(disp_container, columns=cols, show="headings", selectmode="browse")

        self.tree_dispense.heading("id", text="Board ID")
        self.tree_dispense.heading("trigger_ack", text="Trigger ACK")
        self.tree_dispense.heading("job_state", text="Job State (STATUS_D)")
        self.tree_dispense.heading("status", text="Final Verdict")
        self.tree_dispense.heading("elapsed", text="Elapsed (s)")
        self.tree_dispense.heading("notes", text="Notes / Detail")

        self.tree_dispense.column("id", width=70, anchor=tk.CENTER)
        self.tree_dispense.column("trigger_ack", width=170, anchor=tk.W)
        self.tree_dispense.column("job_state", width=170, anchor=tk.CENTER)
        self.tree_dispense.column("status", width=130, anchor=tk.CENTER)
        self.tree_dispense.column("elapsed", width=90, anchor=tk.CENTER)
        self.tree_dispense.column("notes", width=220, anchor=tk.W)

        self._apply_tree_tags(self.tree_dispense)

        sb_disp = ttk.Scrollbar(disp_container, orient=tk.VERTICAL, command=self.tree_dispense.yview)
        self.tree_dispense.configure(yscrollcommand=sb_disp.set)
        self.tree_dispense.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb_disp.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree_dispense.bind("<Double-1>", self._on_dispense_double_click)
        self.tree_dispense.bind("<<TreeviewSelect>>", self._on_dispense_row_select)

    # ── TAB 4: Live Serial Log ───────────────────────────────────────────────

    def _build_log_tab(self, parent):
        ctrl_frame = ttk.Frame(parent)
        ctrl_frame.pack(fill=tk.X, pady=(0, 4))

        self.chk_autoscroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(ctrl_frame, text="Auto-scroll to bottom", variable=self.chk_autoscroll).pack(side=tk.LEFT)

        ttk.Button(ctrl_frame, text="Clear Log", command=self.clear_log).pack(side=tk.RIGHT, padx=4)
        ttk.Button(ctrl_frame, text="Save Log...", command=self.save_log_to_file).pack(side=tk.RIGHT, padx=4)

        log_container = ttk.Frame(parent)
        log_container.pack(fill=tk.BOTH, expand=True)

        self.txt_log = tk.Text(
            log_container,
            wrap=tk.WORD,
            font=("Consolas", 9),
            background="#1e1e1e",
            foreground="#d4d4d4",
            insertbackground="white",
        )
        scroll_log = ttk.Scrollbar(log_container, orient=tk.VERTICAL, command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=scroll_log.set)
        self.txt_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll_log.pack(side=tk.RIGHT, fill=tk.Y)

        self.txt_log.tag_configure("TIME", foreground="#888888")
        self.txt_log.tag_configure("TX", foreground="#4fc1ff")
        self.txt_log.tag_configure("RX", foreground="#dcdcaa")
        self.txt_log.tag_configure("PASS", foreground="#4ec9b0", font=("Consolas", 9, "bold"))
        self.txt_log.tag_configure("FAIL", foreground="#f44747", font=("Consolas", 9, "bold"))
        self.txt_log.tag_configure("RETRY", foreground="#ce9178")
        self.txt_log.tag_configure("INFO", foreground="#9cdcfe")
        self.txt_log.tag_configure("WARN", foreground="#d7ba7d")
        self.txt_log.tag_configure("ERROR", foreground="#f44747")

    # ── TAB 5: Direct Diagnostics / Quick Commands ───────────────────────────

    def _build_diag_tab(self, parent):
        # Scrollable container so all buttons and sections fit on any screen size
        canvas = tk.Canvas(parent, highlightthickness=0)
        v_scroll = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=canvas.yview)
        scroll_content = ttk.Frame(canvas, padding=6)

        scroll_content.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )
        canvas_win = canvas.create_window((0, 0), window=scroll_content, anchor="nw")

        def _on_canvas_resize(e):
            canvas.itemconfig(canvas_win, width=e.width)

        canvas.bind("<Configure>", _on_canvas_resize)
        canvas.configure(yscrollcommand=v_scroll.set)

        def _on_diag_mousewheel(e):
            if canvas.winfo_exists():
                canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")

        canvas.bind("<Enter>", lambda _: canvas.bind_all("<MouseWheel>", _on_diag_mousewheel))
        canvas.bind("<Leave>", lambda _: canvas.unbind_all("<MouseWheel>"))

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        v_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # ── Parameter Controls Frame ─────────────────────────────────────────
        param_frame = ttk.LabelFrame(scroll_content, text=" 🎯 Target Board & Command Parameters ", padding=8)
        param_frame.pack(fill=tk.X, pady=(0, 6))

        # Target ID
        ttk.Label(param_frame, text="Board ID:").grid(row=0, column=0, sticky=tk.W, padx=(0, 4), pady=2)
        self.ent_diag_id = ttk.Spinbox(param_frame, from_=1, to=255, width=6)
        self.ent_diag_id.set(1)
        self.ent_diag_id.grid(row=0, column=1, sticky=tk.W, padx=(0, 16), pady=2)

        # Dispense Qty
        ttk.Label(param_frame, text="Dispense Qty:").grid(row=0, column=2, sticky=tk.W, padx=(0, 4), pady=2)
        self.ent_diag_qty = ttk.Spinbox(param_frame, from_=1, to=100, width=6)
        self.ent_diag_qty.set(5)
        self.ent_diag_qty.grid(row=0, column=3, sticky=tk.W, padx=(0, 16), pady=2)

        # LED Color
        ttk.Label(param_frame, text="LED Color:").grid(row=0, column=4, sticky=tk.W, padx=(0, 4), pady=2)
        self.combo_diag_led_color = ttk.Combobox(
            param_frame,
            values=["RED", "GREEN", "BLUE", "YELLOW", "ORANGE", "PURPLE", "WHITE", "OFF"],
            width=9,
            state="readonly",
        )
        self.combo_diag_led_color.set("RED")
        self.combo_diag_led_color.grid(row=0, column=5, sticky=tk.W, padx=(0, 16), pady=2)

        # Blink Times
        ttk.Label(param_frame, text="Blink (ms):").grid(row=0, column=6, sticky=tk.W, padx=(0, 4), pady=2)
        self.spn_diag_blink_ms = ttk.Spinbox(param_frame, from_=50, to=5000, increment=50, width=6)
        self.spn_diag_blink_ms.set(500)
        self.spn_diag_blink_ms.grid(row=0, column=7, sticky=tk.W, padx=(0, 6), pady=2)

        # ── Group 1: Status & Diagnostic Queries ─────────────────────────────
        query_frame = ttk.LabelFrame(scroll_content, text=" 📡 1. Status & Diagnostic Queries ", padding=8)
        query_frame.pack(fill=tk.X, pady=(0, 6))

        q_row1 = ttk.Frame(query_frame)
        q_row1.pack(fill=tk.X, pady=(0, 4))

        ttk.Button(
            q_row1,
            text="PING_<id>",
            command=lambda: self._send_custom_cmd(f"PING_{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            q_row1,
            text="GET_VERSION_<id>",
            command=lambda: self._send_custom_cmd(f"GET_VERSION_{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            q_row1,
            text="STATUS_D<id>",
            command=lambda: self._send_custom_cmd(f"STATUS_D{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            q_row1,
            text="CHECK_ID_<id>",
            command=lambda: self._send_custom_cmd(f"CHECK_ID_{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        q_row2 = ttk.Frame(query_frame)
        q_row2.pack(fill=tk.X)

        ttk.Button(
            q_row2,
            text="GET_BOARD_ID_<id>",
            command=lambda: self._send_custom_cmd(f"GET_BOARD_ID_{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            q_row2,
            text="GET_ID_SOURCE_<id>",
            command=lambda: self._send_custom_cmd(f"GET_ID_SOURCE_{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            q_row2,
            text="GET_WIFI_STATUS_<id>",
            command=lambda: self._send_custom_cmd(f"GET_WIFI_STATUS_{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            q_row2,
            text="SCAN_MISMATCH (Broadcast)",
            command=lambda: self._send_custom_cmd("SCAN_MISMATCH"),
        ).pack(side=tk.LEFT, padx=3)

        # ── Group 2: Dispenser Motor & Dispensing ────────────────────────────
        disp_frame = ttk.LabelFrame(scroll_content, text=" 💊 2. Dispenser Motor & Dispensing Commands ", padding=8)
        disp_frame.pack(fill=tk.X, pady=(0, 6))

        d_row = ttk.Frame(disp_frame)
        d_row.pack(fill=tk.X)

        ttk.Button(
            d_row,
            text="DISPENSE 1 Pill",
            command=lambda: self._send_custom_cmd(f"DISPENSE_{self.ent_diag_id.get()}_1"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            d_row,
            text="DISPENSE 5 Pills",
            command=lambda: self._send_custom_cmd(f"DISPENSE_{self.ent_diag_id.get()}_5"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            d_row,
            text="DISPENSE Custom Qty",
            command=lambda: self._send_custom_cmd(f"DISPENSE_{self.ent_diag_id.get()}_{self.ent_diag_qty.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            d_row,
            text="⏹ RESET_D<id> (Motor Stop & Reset)",
            style="Danger.TButton",
            command=lambda: self._send_custom_cmd(f"RESET_D{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=8)

        # ── Group 3: ID Source Configuration ─────────────────────────────────
        id_frame = ttk.LabelFrame(scroll_content, text=" ⚙ 3. ID Source Configuration ", padding=8)
        id_frame.pack(fill=tk.X, pady=(0, 6))

        id_row = ttk.Frame(id_frame)
        id_row.pack(fill=tk.X)

        ttk.Button(
            id_row,
            text="SET_ID_SOURCE_HARD_<id> (Use Flash ID)",
            command=lambda: self._send_custom_cmd(f"SET_ID_SOURCE_HARD_{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        ttk.Button(
            id_row,
            text="SET_ID_SOURCE_BOARD_<id> (Use Hardware/DIP ID)",
            command=lambda: self._send_custom_cmd(f"SET_ID_SOURCE_BOARD_{self.ent_diag_id.get()}"),
        ).pack(side=tk.LEFT, padx=3)

        # ── Group 4: LED Manual Overrides & Blinking ─────────────────────────
        led_cmd_frame = ttk.LabelFrame(scroll_content, text=" 💡 4. Multi-Color LED Control & Overrides ", padding=8)
        led_cmd_frame.pack(fill=tk.X, pady=(0, 6))

        # Solid color buttons
        led_row1 = ttk.Frame(led_cmd_frame)
        led_row1.pack(fill=tk.X, pady=(0, 4))

        ttk.Label(led_row1, text="Solid:").pack(side=tk.LEFT, padx=(0, 4))
        colors = ["RED", "GREEN", "BLUE", "YELLOW", "ORANGE", "PURPLE", "WHITE", "OFF"]
        for c in colors:
            ttk.Button(
                led_row1,
                text=c,
                width=7,
                command=lambda col=c: self._send_custom_cmd(f"SET_LED_{self.ent_diag_id.get()}_{col}"),
            ).pack(side=tk.LEFT, padx=2)

        ttk.Button(
            led_row1,
            text="NORMAL (Release)",
            style="Success.TButton",
            command=lambda: self._send_custom_cmd(f"SET_LED_{self.ent_diag_id.get()}_NORMAL"),
        ).pack(side=tk.LEFT, padx=(6, 2))

        # Blink options
        led_row2 = ttk.Frame(led_cmd_frame)
        led_row2.pack(fill=tk.X)

        ttk.Label(led_row2, text="Blink:").pack(side=tk.LEFT, padx=(0, 4))

        ttk.Button(
            led_row2,
            text="Blink Equal (<color>_<ms>)",
            command=lambda: self._send_custom_cmd(
                f"SET_LED_{self.ent_diag_id.get()}_{self.combo_diag_led_color.get()}_{self.spn_diag_blink_ms.get()}"
            ),
        ).pack(side=tk.LEFT, padx=2)

        ttk.Button(
            led_row2,
            text="Fast Blink (200ms)",
            command=lambda: self._send_custom_cmd(
                f"SET_LED_{self.ent_diag_id.get()}_{self.combo_diag_led_color.get()}_200"
            ),
        ).pack(side=tk.LEFT, padx=2)

        ttk.Button(
            led_row2,
            text="Slow Blink (1000ms)",
            command=lambda: self._send_custom_cmd(
                f"SET_LED_{self.ent_diag_id.get()}_{self.combo_diag_led_color.get()}_1000"
            ),
        ).pack(side=tk.LEFT, padx=2)

        # ── Group 5: Raw Command Line ────────────────────────────────────────
        raw_frame = ttk.LabelFrame(scroll_content, text=" ⌨ 5. Custom Raw Command Line ", padding=8)
        raw_frame.pack(fill=tk.X, pady=(0, 6))

        r_box = ttk.Frame(raw_frame)
        r_box.pack(fill=tk.X)

        ttk.Label(r_box, text="Preset:").pack(side=tk.LEFT, padx=(0, 4))
        self.combo_raw_preset = ttk.Combobox(
            r_box,
            values=[
                "PING_{id}",
                "GET_VERSION_{id}",
                "STATUS_D{id}",
                "CHECK_ID_{id}",
                "GET_BOARD_ID_{id}",
                "GET_ID_SOURCE_{id}",
                "GET_WIFI_STATUS_{id}",
                "SCAN_MISMATCH",
                "DISPENSE_{id}_5",
                "RESET_D{id}",
                "SET_ID_SOURCE_HARD_{id}",
                "SET_ID_SOURCE_BOARD_{id}",
                "SET_LED_{id}_GREEN",
                "SET_LED_{id}_RED",
                "SET_LED_{id}_NORMAL",
                "SET_LED_{id}_BLUE_500",
            ],
            width=22,
            state="readonly",
        )
        self.combo_raw_preset.pack(side=tk.LEFT, padx=(0, 8))
        self.combo_raw_preset.bind("<<ComboboxSelected>>", self._on_raw_preset_selected)

        ttk.Label(r_box, text="Raw Command:").pack(side=tk.LEFT, padx=(0, 4))
        self.ent_raw_cmd = ttk.Entry(r_box, width=32)
        self.ent_raw_cmd.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        self.ent_raw_cmd.bind("<Return>", lambda e: self._send_custom_cmd(self.ent_raw_cmd.get()))

        ttk.Button(
            r_box, text="Send", width=8, style="Accent.TButton", command=lambda: self._send_custom_cmd(self.ent_raw_cmd.get())
        ).pack(side=tk.LEFT, padx=2)

        # ── Group 6: Live Command Response & History ─────────────────────────
        resp_frame = ttk.LabelFrame(scroll_content, text=" 📟 Command Output & Response History ", padding=8)
        resp_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 4))

        # Status banner
        banner_frame = ttk.Frame(resp_frame)
        banner_frame.pack(fill=tk.X, pady=(0, 4))

        self.lbl_diag_status = ttk.Label(banner_frame, text="● Ready", font=("Segoe UI", 9, "bold"), foreground="#666")
        self.lbl_diag_status.pack(side=tk.LEFT)

        self.lbl_diag_last_cmd = ttk.Label(banner_frame, text="", font=("Segoe UI", 9), foreground="#333")
        self.lbl_diag_last_cmd.pack(side=tk.LEFT, padx=(16, 0))

        self.lbl_diag_last_resp = ttk.Label(banner_frame, text="", font=("Segoe UI", 9, "bold"))
        self.lbl_diag_last_resp.pack(side=tk.LEFT, padx=(16, 0))

        ttk.Button(banner_frame, text="Clear", width=7, command=self._clear_diag_history).pack(side=tk.RIGHT)

        # Output Text Box
        hist_container = ttk.Frame(resp_frame)
        hist_container.pack(fill=tk.BOTH, expand=True)

        self.txt_diag_history = tk.Text(
            hist_container,
            height=7,
            wrap=tk.WORD,
            font=("Consolas", 9),
            background="#1e1e1e",
            foreground="#d4d4d4",
            insertbackground="white",
        )
        sb_diag = ttk.Scrollbar(hist_container, orient=tk.VERTICAL, command=self.txt_diag_history.yview)
        self.txt_diag_history.configure(yscrollcommand=sb_diag.set)
        self.txt_diag_history.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb_diag.pack(side=tk.RIGHT, fill=tk.Y)

        self.txt_diag_history.tag_configure("TIME", foreground="#888888")
        self.txt_diag_history.tag_configure("TX", foreground="#4fc1ff")
        self.txt_diag_history.tag_configure("PASS", foreground="#4ec9b0", font=("Consolas", 9, "bold"))
        self.txt_diag_history.tag_configure("FAIL", foreground="#f44747", font=("Consolas", 9, "bold"))

    def _on_raw_preset_selected(self, event=None):
        template = self.combo_raw_preset.get()
        bid = self.ent_diag_id.get().strip() or "1"
        rendered = template.replace("{id}", bid)
        self.ent_raw_cmd.delete(0, tk.END)
        self.ent_raw_cmd.insert(0, rendered)

    def _clear_diag_history(self):
        self.txt_diag_history.delete("1.0", tk.END)
        self.lbl_diag_status.configure(text="● Cleared", foreground="#666")
        self.lbl_diag_last_cmd.configure(text="")
        self.lbl_diag_last_resp.configure(text="")

    def _apply_tree_tags(self, tree):
        tree.tag_configure("PASS", background="#e8f5e9", foreground="#1b5e20")
        tree.tag_configure("FAIL", background="#ffebee", foreground="#b71c1c")
        tree.tag_configure("RUNNING", background="#e3f2fd", foreground="#0d47a1")
        tree.tag_configure("PENDING", background="#f5f5f5", foreground="#616161")
        tree.tag_configure("WARN", background="#fff8e1", foreground="#e65100")

    # ── Logic & Event Handlers ───────────────────────────────────────────────

    def refresh_ports(self):
        """Scan and populate COM ports dropdown."""
        ports = self.bus.get_available_ports()
        port_strings = [f"{p[0]} - {p[1]}" for p in ports]
        self.port_combo["values"] = port_strings
        if port_strings:
            usb_idx = next((i for i, s in enumerate(port_strings) if "USB" in s.upper()), 0)
            self.port_combo.current(usb_idx)
            self._set_status_msg(f"Detected {len(port_strings)} ports. Selected {ports[usb_idx][0]}.")
        else:
            self.port_combo.set("")
            self._set_status_msg("No serial ports found.")

    def toggle_connection(self):
        """Connect or Disconnect from selected port."""
        if self.bus.is_connected():
            self.bus.disconnect()
            self.btn_connect.configure(text="Connect")
            self.lbl_conn_status.configure(text="● Disconnected", foreground="#d9534f")
            self._set_status_msg("Disconnected from serial bus.")
        else:
            selected = self.port_combo.get()
            if not selected:
                messagebox.showwarning("No Port", "Please select a serial port first.")
                return
            port_name = selected.split(" - ")[0].strip()
            baud = int(self.baud_combo.get())

            ending_map = {"\\n (LF)": "\n", "\\r\\n (CRLF)": "\r\n", "\\r (CR)": "\r"}
            self.bus.line_ending = ending_map.get(self.combo_ending.get(), "\n")

            if self.bus.connect(port=port_name, baudrate=baud):
                self.btn_connect.configure(text="Disconnect")
                self.lbl_conn_status.configure(text=f"● Connected ({port_name})", foreground="#28a745")
                self._set_status_msg(f"Connected to {port_name} @ {baud} baud.")
            else:
                messagebox.showerror("Connection Failed", f"Could not open port {port_name}.")

    def set_range_preset(self, start: int, end: int):
        self.ent_start_id.set(start)
        self.ent_end_id.set(end)
        self.ent_custom_ids.delete(0, tk.END)

    def _on_toggle_bitflip_tolerance(self):
        enabled = self.chk_bitflip_tolerance.get()
        self.bus.set_bitflip_tolerance(enabled)
        mode = "ENABLED (Tolerates @BC motor-inrush bit-flips & busy auto-recovery)" if enabled else "DISABLED (Strict QA mode: exact ACK matching)"
        self.bus.log(f"Bit-flip / noise tolerance: {mode}", "INFO")

    def _get_target_ids(self) -> List[int]:
        custom = self.ent_custom_ids.get().strip()
        if custom:
            return parse_id_range(custom)
        try:
            start = int(self.ent_start_id.get())
            end = int(self.ent_end_id.get())
            return list(range(start, end + 1)) if start <= end else list(range(start, end - 1, -1))
        except ValueError:
            return []

    def abort_all_operations(self):
        """Stop all running tests immediately."""
        self.stop_requested.set()
        self.led_cycle_stop.set()
        if hasattr(self, "tab_unit_test"):
            self.tab_unit_test.abort()
        self._set_status_msg("Aborting operations...")

    # ── Test 1 Logic: Ping Scan ──────────────────────────────────────────────

    def start_ping_scan(self):
        if not self.bus.is_connected():
            messagebox.showwarning("Not Connected", "Please connect to serial port first.")
            return

        target_ids = self._get_target_ids()
        if not target_ids:
            messagebox.showwarning("Invalid Range", "Please enter a valid board ID range.")
            return

        try:
            retries = int(self.spn_retries.get())
            timeout = float(self.spn_timeout.get())
            inter_delay_ms = float(self.spn_inter_delay.get())
        except ValueError:
            messagebox.showerror("Error", "Invalid retry or timeout parameters.")
            return

        self.clear_ping_table()
        for bid in target_ids:
            self.tree_ping.insert("", tk.END, iid=str(bid), values=(bid, "PENDING", "-", "-", "-", "-"), tags=("PENDING",))

        self._start_task(
            target_ids=target_ids,
            task_fn=self._ping_scan_worker,
            args=(target_ids, retries, timeout, inter_delay_ms / 1000.0),
            task_name="Ping Scan",
        )

    def _ping_scan_worker(self, target_ids: List[int], retries: int, timeout: float, inter_delay: float):
        passed = 0
        failed = 0
        total = len(target_ids)

        for idx, bid in enumerate(target_ids, start=1):
            if self.stop_requested.is_set():
                break

            self.ui_update_queue.put(("tree_ping_update", bid, "SCANNING...", "-", "-", "-", "Pinging...", "RUNNING"))
            self.ui_update_queue.put(("progress", idx - 1, total, f"Pinging ID {bid} ({idx}/{total})..."))

            with self.bus_lock:
                res: PingResult = self.bus.ping_board(
                    board_id=bid,
                    retries=retries,
                    timeout=timeout,
                    stop_event=self.stop_requested,
                )

            if res.success:
                passed += 1
                status = "✔ PASS"
                tag = "PASS"
                ver = f"{res.version}" if res.version else "OK"
            else:
                failed += 1
                status = "✘ FAIL"
                tag = "FAIL"
                ver = "OFFLINE"

            latency = f"{res.response_time_ms:.1f}"
            attempts = f"{res.attempts}/{retries}"
            raw = (res.raw_response.splitlines()[0] if res.raw_response else res.error_msg).strip()

            self.ui_update_queue.put(("tree_ping_update", bid, status, ver, latency, attempts, raw, tag))
            self.ui_update_queue.put(("progress", idx, total, f"Processed {idx}/{total} boards."))

            if idx < total and not self.stop_requested.is_set():
                time.sleep(inter_delay)

        self.ui_update_queue.put(("task_finished", total, passed, failed, "Ping Scan"))

    def ping_single_id(self):
        if not self.bus.is_connected():
            messagebox.showwarning("Not Connected", "Please connect to serial port first.")
            return

        try:
            bid = int(self.ent_single_ping_id.get())
            retries = int(self.spn_retries.get())
            timeout = float(self.spn_timeout.get())
        except ValueError:
            return

        iid = str(bid)
        if not self.tree_ping.exists(iid):
            self.tree_ping.insert("", tk.END, iid=iid, values=(bid, "SCANNING...", "-", "-", "-", "Pinging..."), tags=("RUNNING",))

        def _worker():
            with self.bus_lock:
                res = self.bus.ping_board(board_id=bid, retries=retries, timeout=timeout, stop_event=self.stop_requested)
            status = "✔ PASS" if res.success else "✘ FAIL"
            tag = "PASS" if res.success else "FAIL"
            ver = f"{res.version}" if res.version else ("OFFLINE" if not res.success else "OK")
            latency = f"{res.response_time_ms:.1f}"
            attempts = f"{res.attempts}/{retries}"
            raw = (res.raw_response.splitlines()[0] if res.raw_response else res.error_msg).strip()
            self.ui_update_queue.put(("tree_ping_update", bid, status, ver, latency, attempts, raw, tag))

        threading.Thread(target=_worker, daemon=True).start()

    # ── Test 2 Logic: LED Color Verification ─────────────────────────────────

    def apply_led_color_to_all(self, color: str):
        """Send SET_LED_<id>_<color> to all boards in target range."""
        if not self.bus.is_connected():
            messagebox.showwarning("Not Connected", "Please connect to serial port first.")
            return

        target_ids = self._get_target_ids()
        if not target_ids:
            messagebox.showwarning("No Targets", "Please specify target board IDs on the left.")
            return

        # Prepare LED table
        for bid in target_ids:
            iid = str(bid)
            if not self.tree_led.exists(iid):
                self.tree_led.insert("", tk.END, iid=iid, values=(bid, color, "Pending...", "PENDING", "-"), tags=("PENDING",))
            else:
                curr_vals = list(self.tree_led.item(iid, "values"))
                curr_vals[1] = color
                curr_vals[2] = "Sending..."
                self.tree_led.item(iid, values=curr_vals, tags=("RUNNING",))

        self._start_task(
            target_ids=target_ids,
            task_fn=self._led_set_worker,
            args=(target_ids, color),
            task_name=f"Set LED {color}",
        )

    def _led_set_worker(self, target_ids: List[int], color: str):
        total = len(target_ids)
        passed = 0
        failed = 0

        for idx, bid in enumerate(target_ids, start=1):
            if self.stop_requested.is_set():
                break

            self.ui_update_queue.put(("progress", idx - 1, total, f"Setting Board {bid} to {color}..."))

            with self.bus_lock:
                ok, resp = self.bus.set_led(bid, color)

            ack_text = resp if ok else "Timeout / No ACK"
            # Visual inspection is kept PENDING for the operator to verify
            tag = "PASS" if ok else "WARN"
            verdict = "WAITING CHECK" if ok else "NO ACK"
            if ok:
                passed += 1
            else:
                failed += 1

            self.ui_update_queue.put(("tree_led_update", bid, color, ack_text, verdict, f"ACK: {ok}", tag))
            time.sleep(0.04)

        self.ui_update_queue.put(("task_finished", total, passed, failed, f"Set LED {color}"))

    def start_led_auto_cycle(self):
        """Automatically step through each color with a configurable pause."""
        if not self.bus.is_connected():
            messagebox.showwarning("Not Connected", "Please connect to serial port first.")
            return

        target_ids = self._get_target_ids()
        if not target_ids:
            messagebox.showwarning("No Targets", "Please specify target board IDs on the left.")
            return

        try:
            pause_sec = float(self.spn_led_cycle_sec.get())
        except ValueError:
            pause_sec = 1.5

        self.led_cycle_stop.clear()
        self.btn_led_cycle.configure(state=tk.DISABLED)
        self.btn_led_cycle_stop.configure(state=tk.NORMAL)
        self.btn_global_stop.configure(state=tk.NORMAL)

        def _cycle_worker():
            color_sequence = ["RED", "GREEN", "BLUE", "YELLOW", "ORANGE", "PURPLE", "WHITE", "OFF", "NORMAL"]
            self.ui_update_queue.put(("log", "Starting automated LED color cycle test...", "INFO"))

            for col in color_sequence:
                if self.led_cycle_stop.is_set() or self.stop_requested.is_set():
                    break

                self.ui_update_queue.put(("log", f"Switching all boards to color: {col}", "INFO"))
                for bid in target_ids:
                    if self.led_cycle_stop.is_set() or self.stop_requested.is_set():
                        break
                    with self.bus_lock:
                        ok, resp = self.bus.set_led(bid, col)
                    tag = "PASS" if ok else "WARN"
                    self.ui_update_queue.put(("tree_led_update", bid, col, resp, "VERIFYING", f"Cycling: {col}", tag))
                    time.sleep(0.03)

                # Wait pause duration between colors
                t_end = time.time() + pause_sec
                while time.time() < t_end:
                    if self.led_cycle_stop.is_set() or self.stop_requested.is_set():
                        break
                    time.sleep(0.1)

            self.ui_update_queue.put(("led_cycle_done", None))

        threading.Thread(target=_cycle_worker, daemon=True).start()

    def stop_led_auto_cycle(self):
        self.led_cycle_stop.set()
        self.btn_led_cycle.configure(state=tk.NORMAL)
        self.btn_led_cycle_stop.configure(state=tk.DISABLED)

    def mark_all_led_pass(self):
        """Mark visual inspection as PASS for all boards currently in the table."""
        for item in self.tree_led.get_children():
            vals = list(self.tree_led.item(item, "values"))
            vals[3] = "✔ PASS"
            vals[4] = "Operator verified OK"
            self.tree_led.item(item, values=vals, tags=("PASS",))

    def mark_selected_led_fail(self):
        item = self.tree_led.focus()
        if item:
            vals = list(self.tree_led.item(item, "values"))
            vals[3] = "✘ FAIL"
            vals[4] = "Operator flagged: Color incorrect / LED out"
            self.tree_led.item(item, values=vals, tags=("FAIL",))

    def mark_selected_led_pass(self):
        item = self.tree_led.focus()
        if item:
            vals = list(self.tree_led.item(item, "values"))
            vals[3] = "✔ PASS"
            vals[4] = "Operator verified OK"
            self.tree_led.item(item, values=vals, tags=("PASS",))

    def _on_led_double_click(self, event):
        """Toggle Pass/Fail on double click."""
        item = self.tree_led.focus()
        if item:
            vals = list(self.tree_led.item(item, "values"))
            if "PASS" in vals[3]:
                vals[3] = "✘ FAIL"
                vals[4] = "Operator manual FAIL"
                tag = "FAIL"
            else:
                vals[3] = "✔ PASS"
                vals[4] = "Operator manual PASS"
                tag = "PASS"
            self.tree_led.item(item, values=vals, tags=(tag,))

    def _on_dispense_row_select(self, event):
        item = self.tree_dispense.focus()
        if item:
            try:
                self.spn_single_dispense_id.set(int(item))
            except (ValueError, TypeError):
                pass

    def stop_dispenser_polling(self):
        """Cleanly stop dispenser test (stops current motor and leaves table intact)."""
        self.stop_requested.set()
        self.skip_dispense_requested.set()
        self.btn_skip_dispense.configure(state=tk.DISABLED)
        self.btn_stop_dispense.configure(state=tk.DISABLED)
        self._set_status_msg("Stopping dispenser test...")

    def skip_current_dispenser(self):
        """Skip current board during dispenser test, stop its motor, and advance / end."""
        self.skip_dispense_requested.set()
        self._set_status_msg("Skipping current board...")

    # ── Test 3 Logic: Dispenser Verification Flowchart ────────────────────────

    def start_dispenser_test_all(self):
        """
        Start Sequence Test:
        - Trigger board 1 with set number of pills (default 5)
        - Spam check STATUS_D board 1 with 1 sec delay in each check
        - If status is done -> pass
        - Move to next board
        - While spam check, Skip button skips this board and moves to next board
        """
        if not self.bus.is_connected():
            messagebox.showwarning("Not Connected", "Please connect to serial port first.")
            return

        target_ids = self._get_target_ids()
        if not target_ids:
            messagebox.showwarning("No Targets", "Please specify target board IDs on the left.")
            return

        try:
            qty = int(self.spn_dispense_qty.get())
        except ValueError:
            messagebox.showerror("Invalid Input", "Please enter valid Pill count.")
            return

        # Initialize table rows to QUEUED state
        for bid in target_ids:
            iid = str(bid)
            if not self.tree_dispense.exists(iid):
                self.tree_dispense.insert(
                    "", tk.END, iid=iid, values=(bid, "Pending...", "IDLE", "QUEUED", "0.0", "Waiting for turn..."), tags=("PENDING",)
                )
            else:
                self.tree_dispense.item(
                    iid, values=(bid, "Pending...", "IDLE", "QUEUED", "0.0", "Waiting for turn..."), tags=("PENDING",)
                )

        self._start_task(
            target_ids=target_ids,
            task_fn=self._dispenser_test_worker,
            args=(target_ids, qty),
            task_name=f"Sequence Dispense ({len(target_ids)} boards, {qty} pills)",
        )

    def start_dispenser_test_single(self):
        """
        Start 1 Board Test:
        - Trigger board n with set number of pills
        - Spam check STATUS_D board n with 1 sec delay
        - If status is done -> pass
        - While spam check, Skip button ends single board check
        """
        if not self.bus.is_connected():
            messagebox.showwarning("Not Connected", "Please connect to serial port first.")
            return

        try:
            bid = int(self.spn_single_dispense_id.get())
            qty = int(self.spn_dispense_qty.get())
        except ValueError:
            messagebox.showerror("Invalid Input", "Please enter valid Board ID and Pill count.")
            return

        iid = str(bid)
        if not self.tree_dispense.exists(iid):
            self.tree_dispense.insert(
                "", tk.END, iid=iid, values=(bid, "Pending...", "IDLE", "QUEUED", "0.0", "Starting..."), tags=("PENDING",)
            )
        else:
            self.tree_dispense.item(
                iid, values=(bid, "Pending...", "IDLE", "QUEUED", "0.0", "Starting..."), tags=("PENDING",)
            )

        self._start_task(
            target_ids=[bid],
            task_fn=self._dispenser_test_worker,
            args=([bid], qty),
            task_name=f"Dispense Board {bid} ({qty} pills)",
        )

    def _dispenser_test_worker(self, target_ids: List[int], qty: int):
        """
        Worker implementing the user's dispenser flowchart:
        Sequence Test:
          1. Trigger board with set number of pills (default 5).
          2. Spam check STATUS_D<bid> with 1 sec delay between checks.
          3. If status is done -> pass, move to next board.
          4. While spam checking, Skip button stops status check, stops motor via RESET_D, and moves to next board.
        Single Board Test:
          1. Trigger board n with set number of pills.
          2. Spam check STATUS_D<n> with 1 sec delay.
          3. If status is done -> pass, finish.
          4. While spam checking, Skip button ends single board check and stops motor.
        """
        total = len(target_ids)
        passed = 0
        failed = 0
        is_single = (total == 1)
        test_title = f"Board {target_ids[0]}" if is_single else f"{total} Boards"

        self.skip_dispense_requested.clear()
        self.ui_update_queue.put(("dispense_running", True))
        self.ui_update_queue.put(("log", f"Starting Dispenser Test for {test_title} (target: {qty} pills, 1s check delay)...", "INFO"))

        try:
            for idx, bid in enumerate(target_ids, start=1):
                if self.stop_requested.is_set():
                    break

                self.skip_dispense_requested.clear()
                board_start_t = time.time()

                self.ui_update_queue.put(("progress", idx - 1, total, f"Testing Board {bid} ({idx}/{total})..."))
                self.ui_update_queue.put(("log", f"▶ Triggering Board {bid}: DISPENSE_{bid}_{qty}...", "INFO"))

                # Step 1: Trigger DISPENSE on this board
                with self.bus_lock:
                    ok, resp = self.bus.trigger_dispense(bid, quantity=qty)

                if not ok:
                    failed += 1
                    elapsed = time.time() - board_start_t
                    self.ui_update_queue.put((
                        "tree_dispense_update",
                        bid,
                        resp,
                        "TRIGGER FAIL",
                        "✘ FAIL",
                        f"{elapsed:.1f}",
                        f"Trigger Failed ({resp})",
                        "FAIL"
                    ))
                    self.ui_update_queue.put(("log", f"[FAIL] Board {bid} failed to trigger DISPENSE: {resp}", "FAIL"))
                    time.sleep(0.5)
                    continue

                # Board triggered successfully, motor is running
                self.ui_update_queue.put((
                    "tree_dispense_update",
                    bid,
                    resp,
                    "MOTOR ON",
                    "DISPENSING",
                    "0.0",
                    f"Motor running — wave finger for {qty} pill(s)",
                    "RUNNING"
                ))

                # Allow RS-485 transceiver on ESP32 to switch back from TX to RX
                time.sleep(0.15)

                # Step 2: Spam check STATUS_D<bid> with 1 sec delay
                board_done = False
                board_skipped = False
                board_failed = False

                while not self.stop_requested.is_set():
                    # Check for operator Skip button
                    if self.skip_dispense_requested.is_set():
                        self.skip_dispense_requested.clear()
                        board_skipped = True
                        self.ui_update_queue.put(("log", f"[SKIP] Operator skipped Board {bid}. Stopping motor with RESET_D...", "WARN"))
                        with self.bus_lock:
                            self.bus.reset_dispenser(bid)
                        elapsed = time.time() - board_start_t
                        self.ui_update_queue.put((
                            "tree_dispense_update",
                            bid,
                            resp,
                            "RESET_STOPPED",
                            "✘ SKIPPED",
                            f"{elapsed:.1f}",
                            "Operator skipped board",
                            "FAIL"
                        ))
                        break  # Stop spamming status check!

                    # Query STATUS_D<bid>
                    with self.bus_lock:
                        q_ok, state_type, raw_resp = self.bus.get_dispenser_status(bid)

                    elapsed = time.time() - board_start_t

                    if state_type == "DONE":
                        board_done = True
                        self.ui_update_queue.put((
                            "tree_dispense_update",
                            bid,
                            resp,
                            raw_resp,
                            "✔ PASS",
                            f"{elapsed:.1f}",
                            f"Finished {qty} pill(s)! ({raw_resp})",
                            "PASS"
                        ))
                        self.ui_update_queue.put(("log", f"[PASS] Board {bid} completed dispense: {raw_resp} in {elapsed:.1f}s", "PASS"))
                        break  # Finished! Move to next board

                    elif state_type == "ERROR":
                        board_failed = True
                        with self.bus_lock:
                            self.bus.reset_dispenser(bid)
                        self.ui_update_queue.put((
                            "tree_dispense_update",
                            bid,
                            resp,
                            raw_resp,
                            "✘ FAIL",
                            f"{elapsed:.1f}",
                            f"Board error ({raw_resp})",
                            "FAIL"
                        ))
                        self.ui_update_queue.put(("log", f"[FAIL] Board {bid} reported ERROR ({raw_resp})", "FAIL"))
                        break

                    elif state_type == "BUSY":
                        count_match = re.search(r"BUSY_(\d+)/(\d+)", raw_resp)
                        if count_match:
                            c_curr, c_tot = count_match.group(1), count_match.group(2)
                            display_note = f"Wave finger: {c_curr}/{c_tot} counted ({elapsed:.0f}s)"
                        else:
                            display_note = f"Motor running — wave finger for {qty} pill(s) ({elapsed:.0f}s)"

                        self.ui_update_queue.put((
                            "tree_dispense_update",
                            bid,
                            resp,
                            raw_resp,
                            "👋 TESTING",
                            f"{elapsed:.1f}",
                            display_note,
                            "RUNNING"
                        ))

                    else:
                        # Timeout or transient bus glitch during query — log & show exact reason
                        self.ui_update_queue.put(("log", f"[WARN] Board {bid} STATUS_D{bid} -> {state_type}: {raw_resp}", "WARN"))
                        self.ui_update_queue.put((
                            "tree_dispense_update",
                            bid,
                            resp,
                            raw_resp,
                            "👋 TESTING",
                            f"{elapsed:.1f}",
                            f"Checking status ({state_type}): {raw_resp}",
                            "RUNNING"
                        ))

                    # 1 sec delay between checks, immediately responsive to Skip and Stop
                    for _ in range(10):
                        if self.stop_requested.is_set() or self.skip_dispense_requested.is_set():
                            break
                        time.sleep(0.1)

                # If test was stopped globally while this board was still running:
                if self.stop_requested.is_set() and not board_done and not board_skipped and not board_failed:
                    with self.bus_lock:
                        self.bus.reset_dispenser(bid)
                    elapsed = time.time() - board_start_t
                    self.ui_update_queue.put((
                        "tree_dispense_update",
                        bid,
                        resp,
                        "RESET_STOPPED",
                        "STOPPED",
                        f"{elapsed:.1f}",
                        "Test stopped by operator",
                        "WARN"
                    ))

                if board_done:
                    passed += 1
                else:
                    failed += 1

                # Brief idle gap between sequential boards
                if not self.stop_requested.is_set() and idx < total:
                    time.sleep(0.5)

        except Exception as ex:
            import traceback
            traceback.print_exc()
            self.ui_update_queue.put(("log", f"[ERROR] Dispenser worker exception: {ex}", "ERROR"))
            for bid in target_ids:
                try:
                    with self.bus_lock:
                        self.bus.reset_dispenser(bid)
                except Exception:
                    pass
        finally:
            self.ui_update_queue.put(("dispense_running", False))
            self.ui_update_queue.put(("task_finished", total, passed, failed, f"Dispense {qty} Pills ({test_title})"))

    def mark_selected_dispense_fail(self):
        """Operator manual fail button for mechanical jams or sensor counting faults."""
        item = self.tree_dispense.focus()
        if not item:
            messagebox.showinfo("Select Board", "Please select a board row in the Dispenser table first.")
            return

        vals = list(self.tree_dispense.item(item, "values"))
        vals[3] = "✘ MANUAL FAIL"
        vals[5] = "Operator flagged: Mechanical Jam / Count Mismatch"
        self.tree_dispense.item(item, values=vals, tags=("FAIL",))
        self._queue_log(f"Operator manually marked Board ID {vals[0]} as FAIL", "FAIL")

    def mark_selected_dispense_pass(self):
        item = self.tree_dispense.focus()
        if not item:
            return
        vals = list(self.tree_dispense.item(item, "values"))
        vals[3] = "✔ MANUAL PASS"
        vals[5] = "Operator manually verified pills"
        self.tree_dispense.item(item, values=vals, tags=("PASS",))
        self._queue_log(f"Operator manually marked Board ID {vals[0]} as PASS", "PASS")

    def _on_dispense_double_click(self, event):
        """Toggle Pass / Fail on double click."""
        item = self.tree_dispense.focus()
        if item:
            vals = list(self.tree_dispense.item(item, "values"))
            if "PASS" in vals[3]:
                vals[3] = "✘ MANUAL FAIL"
                vals[5] = "Operator flagged FAIL"
                tag = "FAIL"
            else:
                vals[3] = "✔ MANUAL PASS"
                vals[5] = "Operator verified PASS"
                tag = "PASS"
            self.tree_dispense.item(item, values=vals, tags=(tag,))

    def reset_selected_dispenser(self):
        """Send RESET_D<id> to stop motor on selected board."""
        item = self.tree_dispense.focus()
        if not item:
            return
        bid = int(item)

        def _worker():
            with self.bus_lock:
                ok, resp = self.bus.reset_dispenser(bid)
            self.ui_update_queue.put(("log", f"RESET_D{bid} -> {resp}", "INFO" if ok else "WARN"))

        threading.Thread(target=_worker, daemon=True).start()

    def reset_all_dispensers(self):
        """Emergency Stop: Send RESET_D to all target boards."""
        target_ids = self._get_target_ids()
        if not target_ids:
            return

        self.stop_requested.set()
        self._set_status_msg("Sending RESET_D to all boards...")

        def _worker():
            for bid in target_ids:
                with self.bus_lock:
                    self.bus.reset_dispenser(bid)
                time.sleep(0.03)
            self.ui_update_queue.put(("log", "Emergency RESET sent to all target dispensers.", "WARN"))

        threading.Thread(target=_worker, daemon=True).start()

    # ── Task Execution Helper ────────────────────────────────────────────────

    def _start_task(self, target_ids: List[int], task_fn, args, task_name: str):
        self.is_busy = True
        self.stop_requested.clear()
        self.btn_global_stop.configure(state=tk.NORMAL)
        self.btn_ping_scan.configure(state=tk.DISABLED)
        self.btn_single_ping.configure(state=tk.DISABLED)
        self.btn_start_dispense.configure(state=tk.DISABLED)
        self.btn_single_dispense.configure(state=tk.DISABLED)
        self.btn_stop_dispense.configure(state=tk.NORMAL)
        if task_fn == self._dispenser_test_worker:
            self.btn_skip_dispense.configure(state=tk.NORMAL)
        else:
            self.btn_skip_dispense.configure(state=tk.DISABLED)

        self._update_stats(total=len(target_ids), passed=0, failed=0)
        self.prog_bar["maximum"] = len(target_ids)
        self.prog_bar["value"] = 0
        self.lbl_progress_text.configure(text=f"Starting {task_name}...")

        self.worker_thread = threading.Thread(target=task_fn, args=args, daemon=True)
        self.worker_thread.start()

    # ── Direct Diagnostics Command ───────────────────────────────────────────

    def _send_custom_cmd(self, cmd: str):
        cmd = cmd.strip()
        if not cmd:
            return
        if not self.bus.is_connected():
            messagebox.showwarning("Not Connected", "Please connect to serial port first.")
            return

        def _worker():
            t0 = time.perf_counter()
            with self.bus_lock:
                ok, resp, attempts = self.bus.query(cmd, timeout=0.8, retries=2)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            tag = "PASS" if ok else "FAIL"
            self.ui_update_queue.put(("log", f"Response: {resp} (OK: {ok})", tag))
            self.ui_update_queue.put(("diag_result", cmd, resp, ok, elapsed_ms, attempts))

        threading.Thread(target=_worker, daemon=True).start()

    def _update_diag_display(self, cmd: str, resp: str, ok: bool, elapsed_ms: float, attempts: int):
        status_text = f"✔ PASS ({elapsed_ms:.1f}ms, {attempts} try)" if ok else f"✘ TIMEOUT / NO ACK ({elapsed_ms:.1f}ms)"
        color = "#1b5e20" if ok else "#b71c1c"
        if hasattr(self, "lbl_diag_status"):
            self.lbl_diag_status.configure(text=status_text, foreground=color)
        if hasattr(self, "lbl_diag_last_cmd"):
            self.lbl_diag_last_cmd.configure(text=f"Sent: {cmd}")
        if hasattr(self, "lbl_diag_last_resp"):
            self.lbl_diag_last_resp.configure(text=f"Reply: {resp}", foreground=color)
        if hasattr(self, "txt_diag_history"):
            ts = datetime.now().strftime("%H:%M:%S")
            self.txt_diag_history.insert(tk.END, f"[{ts}] -> {cmd}\n", "TX")
            tag = "PASS" if ok else "FAIL"
            self.txt_diag_history.insert(tk.END, f"[{ts}] <- {resp}  ({elapsed_ms:.1f}ms)\n", tag)
            self.txt_diag_history.see(tk.END)

    # ── Queue Processing & UI updates ────────────────────────────────────────

    def _queue_log(self, message: str, level: str):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.log_queue.put((ts, level, message))

    def _process_queues(self):
        # Process log
        while not self.log_queue.empty():
            ts, level, msg = self.log_queue.get_nowait()
            self._append_log_view(ts, level, msg)

        # Process UI updates
        while not self.ui_update_queue.empty():
            msg_type, *args = self.ui_update_queue.get_nowait()

            if msg_type == "tree_ping_update":
                bid, status, ver, latency, attempts, raw, tag = args
                iid = str(bid)
                if not self.tree_ping.exists(iid):
                    self.tree_ping.insert("", tk.END, iid=iid, values=(bid, status, ver, latency, attempts, raw), tags=(tag,))
                else:
                    self.tree_ping.item(iid, values=(bid, status, ver, latency, attempts, raw), tags=(tag,))

            elif msg_type == "tree_led_update":
                bid, color, ack_text, verdict, notes, tag = args
                iid = str(bid)
                if not self.tree_led.exists(iid):
                    self.tree_led.insert("", tk.END, iid=iid, values=(bid, color, ack_text, verdict, notes), tags=(tag,))
                else:
                    self.tree_led.item(iid, values=(bid, color, ack_text, verdict, notes), tags=(tag,))

            elif msg_type == "tree_dispense_update":
                bid, ack, job_state, status, elapsed, notes, tag = args
                iid = str(bid)
                if not self.tree_dispense.exists(iid):
                    self.tree_dispense.insert(
                        "", tk.END, iid=iid, values=(bid, ack, job_state, status, elapsed, notes), tags=(tag,)
                    )
                else:
                    self.tree_dispense.item(
                        iid, values=(bid, ack, job_state, status, elapsed, notes), tags=(tag,)
                    )

            elif msg_type == "progress":
                val, total, text = args
                self.prog_bar["value"] = val
                self.lbl_progress_text.configure(text=text)

            elif msg_type == "task_finished":
                total, passed, failed, task_name = args
                self.is_busy = False
                self.btn_global_stop.configure(state=tk.DISABLED)
                self.btn_ping_scan.configure(state=tk.NORMAL)
                self.btn_single_ping.configure(state=tk.NORMAL)
                self.btn_start_dispense.configure(state=tk.NORMAL)
                self.btn_single_dispense.configure(state=tk.NORMAL)
                self.btn_stop_dispense.configure(state=tk.DISABLED)
                self.btn_skip_dispense.configure(state=tk.DISABLED)
                self.prog_bar["value"] = total
                self._update_stats(total, passed, failed)
                self.lbl_progress_text.configure(text=f"{task_name} complete: {passed}/{total} Passed.")
                self._set_status_msg(f"{task_name} finished. Passed: {passed}, Failed: {failed}.")

            elif msg_type == "dispense_running":
                is_running = args[0]
                self.btn_skip_dispense.configure(state=tk.NORMAL if is_running else tk.DISABLED)
                self.btn_stop_dispense.configure(state=tk.NORMAL if is_running else tk.DISABLED)

            elif msg_type == "led_cycle_done":
                self.btn_led_cycle.configure(state=tk.NORMAL)
                self.btn_led_cycle_stop.configure(state=tk.DISABLED)
                self.btn_global_stop.configure(state=tk.DISABLED)
                self._set_status_msg("LED color cycle finished.")

            elif msg_type == "log":
                msg, level = args
                ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                self._append_log_view(ts, level, msg)

            elif msg_type == "diag_result":
                cmd, resp, ok, elapsed_ms, attempts = args
                self._update_diag_display(cmd, resp, ok, elapsed_ms, attempts)

        self.after(50, self._process_queues)

    def _append_log_view(self, ts: str, level: str, msg: str):
        self.txt_log.insert(tk.END, f"[{ts}] ", "TIME")
        tag = level.upper() if level.upper() in ("TX", "RX", "PASS", "FAIL", "RETRY", "INFO", "WARN", "ERROR") else "INFO"
        self.txt_log.insert(tk.END, f"[{level:<5}] {msg}\n", tag)
        if self.chk_autoscroll.get():
            self.txt_log.see(tk.END)
        if hasattr(self, "tab_unit_test") and not msg.startswith("[UnitTest]"):
            self.tab_unit_test.append_bus_log(ts, level, msg)
        self._print_terminal(ts, level, msg)

    def _print_terminal(self, ts: str, level: str, msg: str):
        try:
            if sys.stdout is not None:
                tag = level.upper() if level.upper() in ("TX", "RX", "PASS", "FAIL", "RETRY", "INFO", "WARN", "ERROR") else "INFO"
                if HAS_COLOR and tag in COLOR_MAP and COLOR_MAP[tag]:
                    sys.stdout.write(f"[{ts}] [{COLOR_MAP[tag]}{level:<5}{Style.RESET_ALL}] {msg}\n")
                else:
                    sys.stdout.write(f"[{ts}] [{level:<5}] {msg}\n")
                sys.stdout.flush()
        except Exception:
            pass

    def _update_stats(self, total: int, passed: int, failed: int):
        self.lbl_stat_total.configure(text=str(total))
        self.lbl_stat_pass.configure(text=str(passed))
        self.lbl_stat_fail.configure(text=str(failed))

    def clear_ping_table(self):
        for item in self.tree_ping.get_children():
            self.tree_ping.delete(item)
        self._update_stats(0, 0, 0)
        self.prog_bar["value"] = 0
        self._set_status_msg("Ping scan grid cleared.")

    def clear_led_table(self):
        for item in self.tree_led.get_children():
            self.tree_led.delete(item)
        self._update_stats(0, 0, 0)
        self.prog_bar["value"] = 0
        self._set_status_msg("LED test grid cleared.")

    def clear_dispense_table(self):
        for item in self.tree_dispense.get_children():
            self.tree_dispense.delete(item)
        self._update_stats(0, 0, 0)
        self.prog_bar["value"] = 0
        self._set_status_msg("Dispenser test grid cleared.")

    def clear_log(self):
        self.txt_log.delete("1.0", tk.END)

    def save_log_to_file(self):
        content = self.txt_log.get("1.0", tk.END).strip()
        if not content:
            return
        filepath = filedialog.asksaveasfilename(
            defaultextension=".log",
            filetypes=[("Log files", "*.log"), ("All files", "*.*")],
            title="Save Log",
        )
        if filepath:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)
            messagebox.showinfo("Saved", f"Log saved to:\n{filepath}")

    def export_tree_to_csv(self, tree: ttk.Treeview, default_name: str = "results.csv"):
        rows = tree.get_children()
        if not rows:
            messagebox.showinfo("No Data", "No table data to export.")
            return

        filepath = filedialog.asksaveasfilename(
            initialfile=default_name,
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            title="Export CSV",
        )
        if filepath:
            cols = [tree.heading(c)["text"] for c in tree["columns"]]
            with open(filepath, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(cols)
                for item in rows:
                    writer.writerow(tree.item(item, "values"))
            messagebox.showinfo("Exported", f"Data exported to:\n{filepath}")

    def _set_status_msg(self, msg: str):
        self.lbl_status_msg.configure(text=msg)

    def _update_clock(self):
        self.lbl_time.configure(text=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self.after(1000, self._update_clock)


def main():
    try:
        if sys.stdout is not None:
            print("=" * 65, flush=True)
            print("  ESP32 RS-485 Daisy-Chain Bus Tester & QA Suite", flush=True)
            print("  Live terminal logging stream active:", flush=True)
            print("=" * 65, flush=True)
        app = DispenserTesterGUI()
        app.mainloop()
    except Exception as e:
        import traceback
        err_str = traceback.format_exc()
        try:
            import tkinter.messagebox as mb
            mb.showerror("Fatal Error", f"Application encountered an error:\n\n{err_str}")
        except Exception:
            pass
        print(f"Error starting GUI: {err_str}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
