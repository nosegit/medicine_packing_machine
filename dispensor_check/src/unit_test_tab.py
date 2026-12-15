"""
Unit Test Tab (Tab 6) for ESP32-C3 Dispenser Board QC
Flow:
  1.   Flash board via USB with binFile patched to HARD_ID = 696
  2.1  Ping with ID == 696 (PING_696)
  2.2  LED cycle test across every color (operator hand-mark PASS / FAIL)
  2.3  Dispenser check for 5 pills (operator hand-check PASS / FAIL)
  2.4  Soft / Pin ID check (ID read from pins == Hardware ID, hand-mark PASS / FAIL)
Board must pass EVERY step to be marked PASS.
"""

import csv
import os
import queue
import re
import threading
import time
from datetime import datetime
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Dict, List, Optional, Tuple

import serial.tools.list_ports

from dispenser_protocol import RS485BusController
from firmware_flasher import (
    FlashArtifactSet,
    flash_board_with_patched_id,
    get_default_bin_dir,
    load_flash_artifacts,
)


REQUIRED_STEPS = ("flash", "ping", "led", "dispense", "soft_id")

STEP_LABELS = {
    "flash": "1. USB Flash (ID=696)",
    "ping": "2.1 Ping (ID=696)",
    "led": "2.2 LED Cycle",
    "dispense": "2.3 Dispense 5 Pills",
    "soft_id": "2.4 Soft/Pin ID Check",
}

LED_CYCLE_COLORS: List[Tuple[str, str]] = [
    ("RED", "#e53935"),
    ("GREEN", "#43a047"),
    ("BLUE", "#1e88e5"),
    ("YELLOW", "#fdd835"),
    ("ORANGE", "#fb8c00"),
    ("PURPLE", "#8e24aa"),
    ("WHITE", "#f5f5f5"),
    ("OFF", "#424242"),
]

BADGE_STYLES = {
    "PENDING": ("PENDING", "#eeeeee", "#555555"),
    "RUNNING": ("RUNNING...", "#bbdefb", "#0d47a1"),
    "PASS": ("✔ PASS", "#c8e6c9", "#1b5e20"),
    "FAIL": ("✘ FAIL", "#ffcdd2", "#b71c1c"),
}


def compute_overall_verdict(step_states: Dict[str, str]) -> Tuple[str, str]:
    """
    Compute overall board QC verdict from individual step states.
    A board is PASS if and only if EVERY required step is PASS.
    Returns (verdict_label, tag).
    """
    states = [step_states.get(k, "PENDING") for k in REQUIRED_STEPS]
    if any(s == "FAIL" for s in states):
        return "✘ FAIL", "FAIL"
    if all(s == "PASS" for s in states):
        return "✔ PASS (ALL TESTS PASSED)", "PASS"
    if any(s == "RUNNING" for s in states):
        return "⏳ IN PROGRESS", "RUNNING"
    return "⏳ INCOMPLETE", "PENDING"


def parse_board_id_from_responses(
    reset_resp: str = "",
    board_id_resp: str = "",
    check_id_resp: str = "",
) -> Tuple[Optional[int], Optional[bool]]:
    """
    Extract the physical pin boardID and match status from firmware responses.
    Returns (board_id_int_or_None, id_match_bool_or_None).
    """
    board_id: Optional[int] = None
    matched: Optional[bool] = None

    m_bid = re.search(r"BOARD_ID_\d+_(-?\d+)", board_id_resp)
    if m_bid:
        board_id = int(m_bid.group(1))
    else:
        m_rst = re.search(r"RESET_DONE_\d+_BOARD_(-?\d+)_(MATCH|MISMATCH)", reset_resp)
        if m_rst:
            board_id = int(m_rst.group(1))

    if re.search(r"\bID_MATCH_\d+\b", check_id_resp):
        matched = True
    else:
        m_mis = re.search(r"ID_MISMATCH_HARD_\d+_BOARD_(-?\d+)", check_id_resp)
        if m_mis:
            matched = False
            if board_id is None:
                board_id = int(m_mis.group(1))
        elif reset_resp:
            m_rst_stat = re.search(r"RESET_DONE_\d+_BOARD_-?\d+_(MATCH|MISMATCH)", reset_resp)
            if m_rst_stat:
                matched = m_rst_stat.group(1) == "MATCH"

    return board_id, matched


class UnitTestTab(ttk.Frame):
    """Guided single-board unit test station tab."""

    def __init__(
        self,
        parent: tk.Widget,
        bus: RS485BusController,
        bus_lock: threading.Lock,
        status_callback: Optional[Callable[[str], None]] = None,
    ):
        super().__init__(parent, padding=6)
        self.bus = bus
        self.bus_lock = bus_lock
        self.status_callback = status_callback

        self.ui_queue: queue.Queue = queue.Queue()
        self.step_states: Dict[str, str] = {k: "PENDING" for k in REQUIRED_STEPS}
        self.step_badges: Dict[str, tk.Label] = {}
        self.unit_counter = 1
        self.last_mac = ""
        self.history_counts = {"total": 0, "pass": 0, "fail": 0}

        # Worker cancellation events
        self.flash_stop_event = threading.Event()
        self.led_stop_event = threading.Event()
        self.dispense_stop_event = threading.Event()
        self.soft_id_stop_event = threading.Event()
        self.any_stop_event = threading.Event()

        self._dispense_active = False
        self._led_active = False
        self._flash_active = False
        self._soft_id_active = False

        self._build_ui()
        self._refresh_usb_ports()
        self._update_firmware_info()
        self._refresh_verdict_banner()
        self.after(50, self._process_ui_queue)

    # ── UI Construction ──────────────────────────────────────────────────────

    def _build_ui(self):
        # Scrollable main region for config + 5 step cards + verdict bar
        top_split = ttk.PanedWindow(self, orient=tk.VERTICAL)
        top_split.pack(fill=tk.BOTH, expand=True)

        steps_outer = ttk.Frame(top_split)
        top_split.add(steps_outer, weight=3)

        canvas = tk.Canvas(steps_outer, highlightthickness=0)
        v_scroll = ttk.Scrollbar(steps_outer, orient=tk.VERTICAL, command=canvas.yview)
        self.scroll_body = ttk.Frame(canvas, padding=(2, 2, 6, 2))

        self.scroll_body.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas_win = canvas.create_window((0, 0), window=self.scroll_body, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(canvas_win, width=e.width))
        canvas.configure(yscrollcommand=v_scroll.set)

        def _on_wheel(e):
            if canvas.winfo_exists():
                canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")

        canvas.bind("<Enter>", lambda _: canvas.bind_all("<MouseWheel>", _on_wheel))
        canvas.bind("<Leave>", lambda _: canvas.unbind_all("<MouseWheel>"))

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        v_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self._build_config_card(self.scroll_body)
        self._build_verdict_bar(self.scroll_body)
        self._build_step1_flash_card(self.scroll_body)
        self._build_step21_ping_card(self.scroll_body)
        self._build_step22_led_card(self.scroll_body)
        self._build_step23_dispense_card(self.scroll_body)
        self._build_step24_soft_id_card(self.scroll_body)
        self._build_custom_flash_card(self.scroll_body)

        # Bottom split: Tested Boards History & Unit Test Console Log
        bottom_pane = ttk.PanedWindow(top_split, orient=tk.HORIZONTAL)
        top_split.add(bottom_pane, weight=2)

        self._build_history_panel(bottom_pane)
        self._build_console_panel(bottom_pane)

    def _build_config_card(self, parent: ttk.Frame):
        cfg = ttk.LabelFrame(parent, text=" ⚙ Unit Test Setup & Firmware Settings ", padding=6)
        cfg.pack(fill=tk.X, pady=(0, 5))

        row1 = ttk.Frame(cfg)
        row1.pack(fill=tk.X, pady=2)

        ttk.Label(row1, text="USB Flash Port:").pack(side=tk.LEFT, padx=(0, 4))
        self.usb_port_combo = ttk.Combobox(row1, width=28, state="readonly")
        self.usb_port_combo.pack(side=tk.LEFT, padx=(0, 4))

        ttk.Button(row1, text="↻", width=3, command=self._refresh_usb_ports).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(row1, text="Upload Baud:").pack(side=tk.LEFT, padx=(0, 4))
        self.usb_baud_combo = ttk.Combobox(
            row1, values=["921600", "460800", "115200"], width=8, state="readonly"
        )
        self.usb_baud_combo.set("921600")
        self.usb_baud_combo.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(row1, text="Patch Test ID:").pack(side=tk.LEFT, padx=(0, 4))
        self.spn_test_id = ttk.Spinbox(row1, from_=1, to=4095, width=5)
        self.spn_test_id.set(696)
        self.spn_test_id.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(row1, text="Unit Label:").pack(side=tk.LEFT, padx=(0, 4))
        self.ent_unit_label = ttk.Entry(row1, width=14)
        self.ent_unit_label.insert(0, f"Unit-{self.unit_counter:03d}")
        self.ent_unit_label.pack(side=tk.LEFT, padx=(0, 8))

        self.chk_auto_ping = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            row1, text="Auto-Ping after Flash", variable=self.chk_auto_ping
        ).pack(side=tk.LEFT, padx=4)

        self.chk_auto_advance = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            row1, text="Auto-Start Next Step", variable=self.chk_auto_advance
        ).pack(side=tk.LEFT, padx=4)

        row2 = ttk.Frame(cfg)
        row2.pack(fill=tk.X, pady=(4, 0))

        ttk.Label(row2, text="binFile Folder:").pack(side=tk.LEFT, padx=(0, 4))
        self.ent_bin_dir = ttk.Entry(row2)
        self.ent_bin_dir.insert(0, get_default_bin_dir())
        self.ent_bin_dir.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        self.ent_bin_dir.bind("<Return>", lambda e: self._update_firmware_info())
        self.ent_bin_dir.bind("<FocusOut>", lambda e: self._update_firmware_info())
        ttk.Button(row2, text="Browse...", width=9, command=self._browse_bin_dir).pack(side=tk.LEFT, padx=(0, 6))

        self.lbl_fw_info = ttk.Label(row2, text="", font=("Segoe UI", 8), foreground="#444")
        self.lbl_fw_info.pack(side=tk.LEFT)

    def _build_verdict_bar(self, parent: ttk.Frame):
        bar = ttk.Frame(parent, relief=tk.GROOVE, padding=6)
        bar.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(bar, text="Overall Board Verdict:", font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT, padx=(2, 8))
        self.lbl_overall_verdict = tk.Label(
            bar,
            text="⏳ INCOMPLETE",
            font=("Segoe UI", 10, "bold"),
            padx=12,
            pady=3,
            relief=tk.RIDGE,
        )
        self.lbl_overall_verdict.pack(side=tk.LEFT, padx=(0, 12))

        self.lbl_mac_info = ttk.Label(bar, text="MAC: -", font=("Segoe UI", 9))
        self.lbl_mac_info.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Button(
            bar,
            text="🔄 Reset Current Board",
            command=self.reset_current_board,
        ).pack(side=tk.RIGHT, padx=(4, 0))

        ttk.Button(
            bar,
            text="💾 Record Result & Next Board",
            style="Accent.TButton",
            command=self.record_and_next_board,
        ).pack(side=tk.RIGHT, padx=4)

    def _make_step_header(self, card: ttk.LabelFrame, step_key: str) -> tk.Label:
        hdr = ttk.Frame(card)
        hdr.pack(fill=tk.X)
        badge = tk.Label(
            hdr,
            text="PENDING",
            font=("Segoe UI", 8, "bold"),
            width=12,
            padx=6,
            pady=2,
            relief=tk.RIDGE,
        )
        badge.pack(side=tk.RIGHT)
        self._apply_badge(badge, "PENDING")
        if not hasattr(self, "step_badges"):
            self.step_badges: Dict[str, tk.Label] = {}
        self.step_badges[step_key] = badge
        return hdr  # caller packs buttons/info on the left of hdr

    def _build_step1_flash_card(self, parent: ttk.Frame):
        card = ttk.LabelFrame(
            parent,
            text=" Step 1: Flash Board via USB (Patch HARD_ID = 696 | QT Py ESP32-C3 | CDC Disabled | 160MHz | Debug None) ",
            padding=6,
        )
        card.pack(fill=tk.X, pady=3)
        hdr = self._make_step_header(card, "flash")

        self.btn_flash = ttk.Button(
            hdr, text="⚡ Flash via USB (ID=696)", style="Accent.TButton", command=self.run_step_flash
        )
        self.btn_flash.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_stop_flash = ttk.Button(
            hdr, text="⏹ Stop Flash", state=tk.DISABLED, command=self.stop_flash
        )
        self.btn_stop_flash.pack(side=tk.LEFT, padx=(0, 10))

        self.lbl_flash_detail = ttk.Label(hdr, text="Ready to flash firmware patched to ID 696.", font=("Segoe UI", 9))
        self.lbl_flash_detail.pack(side=tk.LEFT, fill=tk.X, expand=True)

    def _build_step21_ping_card(self, parent: ttk.Frame):
        card = ttk.LabelFrame(parent, text=" Step 2.1: Ping Test (ID == 696 over RS-485) ", padding=6)
        card.pack(fill=tk.X, pady=3)
        hdr = self._make_step_header(card, "ping")

        self.btn_ping = ttk.Button(
            hdr, text="📡 Run Ping (ID=696)", style="Accent.TButton", command=self.run_step_ping
        )
        self.btn_ping.pack(side=tk.LEFT, padx=(0, 10))

        self.lbl_ping_detail = ttk.Label(hdr, text="Waiting to ping ID 696...", font=("Segoe UI", 9))
        self.lbl_ping_detail.pack(side=tk.LEFT, fill=tk.X, expand=True)

    def _build_step22_led_card(self, parent: ttk.Frame):
        card = ttk.LabelFrame(parent, text=" Step 2.2: LED Cycle Test (Every Color — Hand Mark PASS / FAIL) ", padding=6)
        card.pack(fill=tk.X, pady=3)
        hdr = self._make_step_header(card, "led")

        self.btn_led_cycle = ttk.Button(
            hdr, text="🔁 Cycle Every Color", style="Accent.TButton", command=self.run_step_led_cycle
        )
        self.btn_led_cycle.pack(side=tk.LEFT, padx=(0, 4))

        self.btn_led_stop = ttk.Button(
            hdr, text="⏹ Stop", width=7, state=tk.DISABLED, command=self.stop_led_cycle
        )
        self.btn_led_stop.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Label(hdr, text="Pause(s):").pack(side=tk.LEFT, padx=(0, 2))
        self.spn_led_pause = ttk.Spinbox(hdr, from_=0.3, to=5.0, increment=0.1, width=4)
        self.spn_led_pause.set(0.8)
        self.spn_led_pause.pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_led_swatch = tk.Label(
            hdr, text="  -  ", width=9, font=("Segoe UI", 8, "bold"), relief=tk.SUNKEN, bg="#e0e0e0"
        )
        self.lbl_led_swatch.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(
            hdr, text="✔ Mark PASS", style="Success.TButton", command=lambda: self.mark_step_hand("led", "PASS")
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(
            hdr, text="✘ Mark FAIL", style="Danger.TButton", command=lambda: self.mark_step_hand("led", "FAIL")
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_led_detail = ttk.Label(hdr, text="Cycle all colors & visually verify LED.", font=("Segoe UI", 9))
        self.lbl_led_detail.pack(side=tk.LEFT, fill=tk.X, expand=True)

        # Quick individual color bar
        quick_row = ttk.Frame(card)
        quick_row.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(quick_row, text="Single Color:", font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(0, 4))
        for col_name, _ in LED_CYCLE_COLORS:
            ttk.Button(
                quick_row,
                text=col_name,
                width=7,
                command=lambda c=col_name: self.send_single_led_color(c),
            ).pack(side=tk.LEFT, padx=1)
        ttk.Button(
            quick_row,
            text="NORMAL",
            width=8,
            command=lambda: self.send_single_led_color("NORMAL"),
        ).pack(side=tk.LEFT, padx=(4, 1))

    def _build_step23_dispense_card(self, parent: ttk.Frame):
        card = ttk.LabelFrame(
            parent,
            text=" Step 2.3: Dispenser Check for 5 Pills (Auto-Pass on DONE | 1s Status Poll) ",
            padding=6,
        )
        card.pack(fill=tk.X, pady=3)
        hdr = self._make_step_header(card, "dispense")

        self.btn_dispense_run = ttk.Button(
            hdr, text="💊 Dispense 5 Pills", style="Accent.TButton", command=self.run_step_dispense
        )
        self.btn_dispense_run.pack(side=tk.LEFT, padx=(0, 4))

        self.btn_dispense_poll = ttk.Button(
            hdr, text="🔍 Poll Status (1s)", command=self.run_step_dispense_poll_only
        )
        self.btn_dispense_poll.pack(side=tk.LEFT, padx=(0, 4))

        self.btn_dispense_stop = ttk.Button(
            hdr, text="⏹ Stop Motor (RESET_D)", style="Warning.TButton", command=self.stop_dispense_motor
        )
        self.btn_dispense_stop.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Label(hdr, text="Pills:").pack(side=tk.LEFT, padx=(0, 2))
        self.spn_pills = ttk.Spinbox(hdr, from_=1, to=50, width=4)
        self.spn_pills.set(5)
        self.spn_pills.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(
            hdr, text="✔ Mark PASS", style="Success.TButton", command=lambda: self.mark_step_hand("dispense", "PASS")
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(
            hdr, text="✘ Mark FAIL", style="Danger.TButton", command=lambda: self.mark_step_hand("dispense", "FAIL")
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_dispense_detail = ttk.Label(
            hdr, text="Trigger dispense & spam poll status every 1s (Auto-Pass on DONE).", font=("Segoe UI", 9)
        )
        self.lbl_dispense_detail.pack(side=tk.LEFT, fill=tk.X, expand=True)

    def _build_step24_soft_id_card(self, parent: ttk.Frame):
        card = ttk.LabelFrame(
            parent,
            text=" Step 2.4: Soft/Pin ID Check (Auto-Pass on Match | 1s Pin Poll) ",
            padding=6,
        )
        card.pack(fill=tk.X, pady=3)
        hdr = self._make_step_header(card, "soft_id")

        self.btn_read_id = ttk.Button(
            hdr, text="🔍 Spam Read Pin ID (1s)", style="Accent.TButton", command=self.run_step_soft_id
        )
        self.btn_read_id.pack(side=tk.LEFT, padx=(0, 4))

        self.btn_stop_soft_id = ttk.Button(
            hdr, text="⏹ Stop", state=tk.DISABLED, command=self.stop_soft_id
        )
        self.btn_stop_soft_id.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(
            hdr, text="✔ Mark PASS", style="Success.TButton", command=lambda: self.mark_step_hand("soft_id", "PASS")
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(
            hdr, text="✘ Mark FAIL", style="Danger.TButton", command=lambda: self.mark_step_hand("soft_id", "FAIL")
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_soft_id_detail = ttk.Label(
            hdr, text="Spam reading pin ID every 1s (Auto-Pass when Pin ID == Hardware ID).", font=("Segoe UI", 9)
        )
        self.lbl_soft_id_detail.pack(side=tk.LEFT, fill=tk.X, expand=True)

    def _build_custom_flash_card(self, parent: ttk.Frame):
        card = ttk.LabelFrame(
            parent,
            text=" Flash Custom ID (Manual — Input ID & Flash Yourself, No Auto-Test) ",
            padding=6,
        )
        card.pack(fill=tk.X, pady=3)
        hdr = ttk.Frame(card)
        hdr.pack(fill=tk.X)

        ttk.Label(hdr, text="Custom ID:").pack(side=tk.LEFT, padx=(0, 4))
        self.spn_custom_id = ttk.Spinbox(hdr, from_=1, to=4095, width=6)
        self.spn_custom_id.set(1)
        self.spn_custom_id.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_flash_custom = ttk.Button(
            hdr, text="⚡ Flash Custom ID", style="Accent.TButton", command=self.run_custom_flash
        )
        self.btn_flash_custom.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_stop_custom_flash = ttk.Button(
            hdr, text="⏹ Stop", width=7, state=tk.DISABLED, command=self.stop_flash
        )
        self.btn_stop_custom_flash.pack(side=tk.LEFT, padx=(0, 10))

        self.lbl_custom_flash_detail = ttk.Label(
            hdr, text="Enter a custom ID and click Flash Custom ID to program the board.", font=("Segoe UI", 9)
        )
        self.lbl_custom_flash_detail.pack(side=tk.LEFT, fill=tk.X, expand=True)

    def _build_history_panel(self, parent: ttk.PanedWindow):
        hist_frame = ttk.LabelFrame(parent, text=" 📋 Tested Boards History ", padding=4)
        parent.add(hist_frame, weight=3)

        bar = ttk.Frame(hist_frame)
        bar.pack(fill=tk.X, pady=(0, 3))
        self.lbl_hist_stats = ttk.Label(bar, text="Tested: 0 | Pass: 0 | Fail: 0", font=("Segoe UI", 8, "bold"))
        self.lbl_hist_stats.pack(side=tk.LEFT, padx=2)
        ttk.Button(bar, text="Clear", width=6, command=self._clear_history).pack(side=tk.RIGHT, padx=2)
        ttk.Button(bar, text="Export CSV", width=10, command=self._export_history_csv).pack(side=tk.RIGHT, padx=2)

        cols = ("unit", "mac", "flash", "ping", "led", "dispense", "soft_id", "verdict", "time")
        self.tree_history = ttk.Treeview(hist_frame, columns=cols, show="headings", height=6, selectmode="browse")
        headings = {
            "unit": ("Unit", 72),
            "mac": ("MAC", 115),
            "flash": ("Flash", 55),
            "ping": ("Ping", 55),
            "led": ("LED", 55),
            "dispense": ("5-Pill", 55),
            "soft_id": ("Pin ID", 55),
            "verdict": ("Verdict", 78),
            "time": ("Time", 68),
        }
        for col, (txt, w) in headings.items():
            self.tree_history.heading(col, text=txt)
            self.tree_history.column(col, width=w, anchor=tk.CENTER)

        self.tree_history.tag_configure("PASS", background="#e8f5e9", foreground="#1b5e20")
        self.tree_history.tag_configure("FAIL", background="#ffebee", foreground="#b71c1c")

        sb = ttk.Scrollbar(hist_frame, orient=tk.VERTICAL, command=self.tree_history.yview)
        self.tree_history.configure(yscrollcommand=sb.set)
        self.tree_history.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

    def _build_console_panel(self, parent: ttk.PanedWindow):
        con_frame = ttk.LabelFrame(parent, text=" 🖥 Unit Test Output & Serial Log ", padding=4)
        parent.add(con_frame, weight=2)

        bar = ttk.Frame(con_frame)
        bar.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(bar, text="Flash, Step & Serial Log:", font=("Segoe UI", 8)).pack(side=tk.LEFT)
        self.chk_ut_serial_log = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Show Serial TX/RX", variable=self.chk_ut_serial_log).pack(side=tk.LEFT, padx=(10, 0))
        ttk.Button(bar, text="Clear", width=6, command=lambda: self.txt_ut_log.delete("1.0", tk.END)).pack(side=tk.RIGHT)
        ttk.Button(bar, text="Save...", width=7, command=self._save_ut_log).pack(side=tk.RIGHT, padx=(0, 4))

        self.txt_ut_log = tk.Text(
            con_frame,
            height=6,
            wrap=tk.WORD,
            font=("Consolas", 8),
            background="#1e1e1e",
            foreground="#d4d4d4",
            insertbackground="white",
        )
        sb = ttk.Scrollbar(con_frame, orient=tk.VERTICAL, command=self.txt_ut_log.yview)
        self.txt_ut_log.configure(yscrollcommand=sb.set)
        self.txt_ut_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        self.txt_ut_log.tag_configure("TIME", foreground="#888888")
        self.txt_ut_log.tag_configure("TX", foreground="#4fc1ff")
        self.txt_ut_log.tag_configure("RX", foreground="#dcdcaa")
        self.txt_ut_log.tag_configure("RETRY", foreground="#ce9178")
        self.txt_ut_log.tag_configure("PASS", foreground="#4ec9b0", font=("Consolas", 8, "bold"))
        self.txt_ut_log.tag_configure("FAIL", foreground="#f44747", font=("Consolas", 8, "bold"))
        self.txt_ut_log.tag_configure("INFO", foreground="#9cdcfe")
        self.txt_ut_log.tag_configure("WARN", foreground="#d7ba7d")
        self.txt_ut_log.tag_configure("ERROR", foreground="#f44747")

    def _save_ut_log(self):
        content = self.txt_ut_log.get("1.0", tk.END).strip()
        if not content:
            return
        filepath = filedialog.asksaveasfilename(
            initialfile="unit_test_serial.log",
            defaultextension=".log",
            filetypes=[("Log files", "*.log"), ("All files", "*.*")],
            title="Save Unit Test & Serial Log",
        )
        if filepath:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content + "\n")
            messagebox.showinfo("Saved", f"Log saved to:\n{filepath}")

    # ── Helpers & State Management ───────────────────────────────────────────

    def _get_test_id(self) -> int:
        try:
            return int(self.spn_test_id.get())
        except ValueError:
            return 696

    def _refresh_usb_ports(self):
        ports = serial.tools.list_ports.comports()
        items = [f"{p.device} - {p.description}" for p in ports]
        items.append("DEMO_USB_FLASH - Virtual ESP32-C3 USB Flasher")
        current = self.usb_port_combo.get()
        self.usb_port_combo["values"] = items
        if current in items:
            self.usb_port_combo.set(current)
        elif items:
            # Prefer a USB / JTAG port distinct from the currently connected RS-485 port
            bus_port = self.bus.port if self.bus.is_connected() else ""
            idx = next(
                (i for i, s in enumerate(items) if not s.startswith(bus_port or "\x00") and "DEMO" not in s),
                0,
            )
            self.usb_port_combo.current(idx)

    def _browse_bin_dir(self):
        chosen = filedialog.askdirectory(
            initialdir=self.ent_bin_dir.get() or os.getcwd(),
            title="Select binFile Firmware Folder",
        )
        if chosen:
            self.ent_bin_dir.delete(0, tk.END)
            self.ent_bin_dir.insert(0, chosen)
            self._update_firmware_info()

    def _update_firmware_info(self):
        bin_dir = self.ent_bin_dir.get().strip()
        try:
            art: FlashArtifactSet = load_flash_artifacts(bin_dir)
            cdc = "CDC Disabled" if "CDCOnBoot=default" in art.fqbn else "CDC"
            dbg = "Debug None" if "DebugLevel=none" in art.fqbn else "Debug"
            cpu = "160MHz" if "CPUFreq=160" in art.fqbn else "CPU"
            self.lbl_fw_info.configure(
                text=f"✔ QT Py ESP32-C3 | {cpu} | {cdc} | {dbg} | {art.flash_mode.upper()} {art.flash_freq} {art.flash_size}",
                foreground="#1b5e20",
            )
            self.usb_baud_combo.set(str(art.upload_speed))
        except Exception as ex:
            self.lbl_fw_info.configure(text=f"✘ {ex}", foreground="#b71c1c")

    def _apply_badge(self, badge: tk.Label, state: str):
        text, bg, fg = BADGE_STYLES.get(state, BADGE_STYLES["PENDING"])
        badge.configure(text=text, background=bg, foreground=fg)

    def _set_step_state(self, step_key: str, state: str, detail: Optional[str] = None):
        self.step_states[step_key] = state
        self._apply_badge(self.step_badges[step_key], state)
        detail_map = {
            "flash": self.lbl_flash_detail,
            "ping": self.lbl_ping_detail,
            "led": self.lbl_led_detail,
            "dispense": self.lbl_dispense_detail,
            "soft_id": self.lbl_soft_id_detail,
        }
        if detail is not None and step_key in detail_map:
            detail_map[step_key].configure(text=detail)
        self._refresh_verdict_banner()

    def _refresh_verdict_banner(self):
        verdict, tag = compute_overall_verdict(self.step_states)
        _, bg, fg = BADGE_STYLES[tag]
        self.lbl_overall_verdict.configure(text=verdict, background=bg, foreground=fg)

    def _log(self, msg: str, level: str = "INFO"):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.ui_queue.put(("ut_log", ts, level, msg))
        self.bus.log(f"[UnitTest] {msg}", level)

    def append_bus_log(self, ts: str, level: str, msg: str):
        """Mirror RS-485 bus serial logs (TX/RX/WARN/RETRY) into the Unit Test log panel."""
        if getattr(self, "chk_ut_serial_log", None) and self.chk_ut_serial_log.get():
            self.ui_queue.put(("ut_log", ts, level, msg))

    def _ensure_rs485_connected(self) -> bool:
        if not self.bus.is_connected():
            messagebox.showwarning(
                "RS-485 Not Connected",
                "Please connect the RS-485 Serial Bus at the top bar first (or select DEMO_SIMULATOR).",
            )
            return False
        return True

    def _set_status(self, text: str):
        if self.status_callback:
            self.status_callback(text)

    # ── Step 1: USB Flash (ID=696) ───────────────────────────────────────────

    def _resolve_usb_flash_params(self) -> Optional[Tuple[str, str, int]]:
        """Validate USB flash port, check RS-485 conflict, and return (usb_port, bin_dir, baud)."""
        selected = self.usb_port_combo.get()
        if not selected:
            messagebox.showwarning("No USB Port", "Please select the USB Flash COM port first.")
            return None
        usb_port = selected.split(" - ")[0].strip()

        if self.bus.is_connected() and self.bus.port == usb_port and not usb_port.startswith("DEMO"):
            messagebox.showerror(
                "Port Conflict",
                f"USB Flash port {usb_port} is currently open as the RS-485 Bus port.\n"
                "Select the ESP32-C3 USB-C port, or disconnect the RS-485 port first.",
            )
            return None

        bin_dir = self.ent_bin_dir.get().strip()
        try:
            baud = int(self.usb_baud_combo.get())
        except ValueError:
            baud = 921600
        return usb_port, bin_dir, baud

    def run_step_flash(self):
        if self._flash_active:
            return
        params = self._resolve_usb_flash_params()
        if not params:
            return
        usb_port, bin_dir, baud = params
        test_id = self._get_test_id()

        self._flash_active = True
        self.flash_stop_event.clear()
        self.any_stop_event.clear()
        self.btn_flash.configure(state=tk.DISABLED)
        if hasattr(self, "btn_flash_custom"):
            self.btn_flash_custom.configure(state=tk.DISABLED)
        self.btn_stop_flash.configure(state=tk.NORMAL)
        self._set_step_state("flash", "RUNNING", f"Patching bin to ID={test_id} and flashing {usb_port}...")
        self._set_status(f"Unit Test Step 1: Flashing {usb_port} with ID={test_id}...")

        def _worker():
            def _flash_log(line: str, lvl: str):
                self.ui_queue.put(("ut_log", datetime.now().strftime("%H:%M:%S.%f")[:-3], lvl, line))
                if "Writing at" in line:
                    self.ui_queue.put(("step_detail", "flash", line))

            res = flash_board_with_patched_id(
                port=usb_port,
                bin_dir=bin_dir,
                target_id=test_id,
                baud=baud,
                log_callback=_flash_log,
                stop_event=self.flash_stop_event,
            )

            if res.success:
                mac_txt = f" | MAC: {res.mac_address}" if res.mac_address else ""
                detail = f"Flashed ID={test_id} (was {res.previous_id}) in {res.elapsed_s:.1f}s{mac_txt}"
                self.ui_queue.put(("flash_done", True, detail, res.mac_address))

                # Wait for ESP32-C3 boot (bootloader + ledSelfTest 700ms + mux read + mismatch delay 2.0s) and auto-ping
                if self.chk_auto_ping.get() and self.bus.is_connected() and not self.flash_stop_event.is_set():
                    self.ui_queue.put(("step_result", "ping", "RUNNING", f"Waiting for boot & auto-pinging ID {test_id}..."))
                    self.ui_queue.put(("ut_log", datetime.now().strftime("%H:%M:%S.%f")[:-3], "INFO", f"Waiting for board boot & auto-pinging ID {test_id} (up to 7.5s)..."))
                    boot_t0 = time.time()
                    boot_ok = False
                    time.sleep(1.2)  # brief settle while bootloader / ROM initializes
                    while (time.time() - boot_t0) < 7.5 and not self.flash_stop_event.is_set():
                        with self.bus_lock:
                            res = self.bus.ping_board(board_id=test_id, retries=1, timeout=0.6)
                        if res.success:
                            boot_ok = True
                            detail = f"{res.raw_response} ({res.response_time_ms:.1f}ms, ver={res.version})"
                            self.ui_queue.put(("step_result", "ping", "PASS", detail))
                            self._log(f"Step 2.1 PASS (Auto-Ping): {detail}", "PASS")
                            if not self.flash_stop_event.is_set() and not self.any_stop_event.is_set():
                                self.ui_queue.put(("auto_next_step", "led"))
                            break
                        time.sleep(0.3)

                    if not boot_ok and not self.flash_stop_event.is_set():
                        self.ui_queue.put(("step_result", "ping", "FAIL", f"No response from ID {test_id} within 7.5s after flash. Click 'Run Ping' to retry."))
                        self._log(f"Step 2.1 FAIL: Board ID {test_id} did not respond within 7.5s after flash", "FAIL")
            else:
                self.ui_queue.put(("flash_done", False, f"Flash failed: {res.error_msg}", res.mac_address))

        threading.Thread(target=_worker, daemon=True).start()

    def stop_flash(self):
        self.flash_stop_event.set()
        self._log("Stopping USB flash...", "WARN")

    def run_custom_flash(self):
        """Flash a user-entered custom ID via USB without triggering auto-ping or unit test steps."""
        if self._flash_active:
            return
        try:
            custom_id = int(self.spn_custom_id.get().strip())
        except ValueError:
            messagebox.showwarning("Invalid Custom ID", "Please enter a valid integer ID (1–4095).")
            return
        if not (1 <= custom_id <= 4095):
            messagebox.showwarning("Invalid Custom ID", "Custom ID must be between 1 and 4095.")
            return

        params = self._resolve_usb_flash_params()
        if not params:
            return
        usb_port, bin_dir, baud = params

        self._flash_active = True
        self.flash_stop_event.clear()
        self.btn_flash.configure(state=tk.DISABLED)
        self.btn_flash_custom.configure(state=tk.DISABLED)
        self.btn_stop_flash.configure(state=tk.NORMAL)
        self.btn_stop_custom_flash.configure(state=tk.NORMAL)
        self.lbl_custom_flash_detail.configure(
            text=f"Patching bin to Custom ID={custom_id} and flashing {usb_port}..."
        )
        self._set_status(f"Flashing {usb_port} with Custom ID={custom_id}...")
        self._log(f"Manual Custom Flash started: ID={custom_id} on {usb_port}", "INFO")

        def _worker():
            def _flash_log(line: str, lvl: str):
                self.ui_queue.put(("ut_log", datetime.now().strftime("%H:%M:%S.%f")[:-3], lvl, line))
                if "Writing at" in line:
                    self.ui_queue.put(("custom_flash_detail", line))

            res = flash_board_with_patched_id(
                port=usb_port,
                bin_dir=bin_dir,
                target_id=custom_id,
                baud=baud,
                log_callback=_flash_log,
                stop_event=self.flash_stop_event,
            )

            if res.success:
                mac_txt = f" | MAC: {res.mac_address}" if res.mac_address else ""
                detail = f"✔ Flashed Custom ID={custom_id} (was {res.previous_id}) in {res.elapsed_s:.1f}s{mac_txt}"
                self._log(f"Custom Flash PASS: {detail}", "PASS")
                self.ui_queue.put(("custom_flash_done", True, detail, res.mac_address))
            else:
                detail = f"✘ Custom Flash failed: {res.error_msg}"
                self._log(detail, "FAIL")
                self.ui_queue.put(("custom_flash_done", False, detail, res.mac_address))

        threading.Thread(target=_worker, daemon=True).start()

    # ── Step 2.1: Ping ID == 696 ─────────────────────────────────────────────

    def run_step_ping(self):
        if not self._ensure_rs485_connected():
            return
        test_id = self._get_test_id()
        self.any_stop_event.clear()
        self._set_step_state("ping", "RUNNING", f"Sending PING_{test_id}...")
        self._set_status(f"Unit Test Step 2.1: Pinging ID {test_id}...")

        def _worker():
            with self.bus_lock:
                res = self.bus.ping_board(
                    board_id=test_id,
                    retries=6,
                    timeout=0.8,
                    retry_delay=0.2,
                    stop_event=self.any_stop_event,
                )
            if res.success:
                detail = f"{res.raw_response} ({res.response_time_ms:.1f}ms, ver={res.version})"
                self.ui_queue.put(("step_result", "ping", "PASS", detail))
                self._log(f"Step 2.1 PASS: {detail}", "PASS")
                if not self.any_stop_event.is_set():
                    self.ui_queue.put(("auto_next_step", "led"))
            else:
                detail = f"No response from ID {test_id} ({res.error_msg})"
                self.ui_queue.put(("step_result", "ping", "FAIL", detail))
                self._log(f"Step 2.1 FAIL: {detail}", "FAIL")

        threading.Thread(target=_worker, daemon=True).start()

    # ── Step 2.2: LED Cycle Test (Hand Mark) ─────────────────────────────────

    def run_step_led_cycle(self):
        if not self._ensure_rs485_connected():
            return
        if self._led_active:
            return
        test_id = self._get_test_id()
        try:
            pause_s = max(0.2, float(self.spn_led_pause.get()))
        except ValueError:
            pause_s = 0.8

        self._led_active = True
        self.led_stop_event.clear()
        self.any_stop_event.clear()
        self.btn_led_cycle.configure(state=tk.DISABLED)
        self.btn_led_stop.configure(state=tk.NORMAL)
        self._set_step_state("led", "RUNNING", f"Cycling all LED colors on ID {test_id}...")
        self._set_status(f"Unit Test Step 2.2: Cycling LED colors on ID {test_id}...")

        def _worker():
            ack_ok = 0
            total_colors = len(LED_CYCLE_COLORS)
            completed_cycle = False
            try:
                for idx, (col_name, hex_bg) in enumerate(LED_CYCLE_COLORS, start=1):
                    if self.led_stop_event.is_set() or self.any_stop_event.is_set():
                        break
                    with self.bus_lock:
                        ok, resp = self.bus.set_led(test_id, col_name)
                    if ok:
                        ack_ok += 1
                    self.ui_queue.put(("led_color_ui", col_name, hex_bg, f"[{idx}/{total_colors}] {col_name} -> {resp}"))
                    self._log(f"LED {col_name} ({idx}/{total_colors}): {resp}", "PASS" if ok else "WARN")

                    t_end = time.time() + pause_s
                    while time.time() < t_end:
                        if self.led_stop_event.is_set() or self.any_stop_event.is_set():
                            break
                        time.sleep(0.05)

                completed_cycle = not self.led_stop_event.is_set() and not self.any_stop_event.is_set()
                if completed_cycle:
                    with self.bus_lock:
                        self.bus.set_led(test_id, "NORMAL")
                    self.ui_queue.put(("led_color_ui", "NORMAL", "#e0e0e0", f"Cycle done ({ack_ok}/{total_colors} ACKs). Hand-mark PASS or FAIL."))
                else:
                    with self.bus_lock:
                        self.bus.set_led(test_id, "NORMAL")
                    self.ui_queue.put(("led_color_ui", "STOPPED", "#e0e0e0", "Cycle stopped. Hand-mark PASS or FAIL."))
            finally:
                self.ui_queue.put(("led_cycle_finished", completed_cycle))

        threading.Thread(target=_worker, daemon=True).start()

    def stop_led_cycle(self):
        self.led_stop_event.set()

    def send_single_led_color(self, color: str):
        if not self._ensure_rs485_connected():
            return
        test_id = self._get_test_id()
        hex_map = dict(LED_CYCLE_COLORS)
        hex_bg = hex_map.get(color, "#e0e0e0")

        def _worker():
            with self.bus_lock:
                ok, resp = self.bus.set_led(test_id, color)
            self.ui_queue.put(("led_color_ui", color, hex_bg, f"{color} -> {resp}"))
            self._log(f"LED {color}: {resp}", "PASS" if ok else "WARN")

        threading.Thread(target=_worker, daemon=True).start()

    # ── Step 2.3: Dispenser 5-Pill Check (Auto-Pass on DONE | 1s Poll) ────────

    def run_step_dispense(self):
        """Trigger dispense and spam poll STATUS_D<id> every 1s until DONE -> Auto-Pass."""
        self._start_dispense_worker(trigger=True)

    def run_step_dispense_poll_only(self):
        """Spam poll STATUS_D<id> every 1s without triggering a new dispense -> Auto-Pass on DONE."""
        self._start_dispense_worker(trigger=False)

    def _start_dispense_worker(self, trigger: bool = True):
        if not self._ensure_rs485_connected():
            return
        if self._dispense_active:
            return
        test_id = self._get_test_id()
        try:
            qty = int(self.spn_pills.get())
        except ValueError:
            qty = 5

        self._dispense_active = True
        self.dispense_stop_event.clear()
        self.any_stop_event.clear()
        self.btn_dispense_run.configure(state=tk.DISABLED)
        if hasattr(self, "btn_dispense_poll"):
            self.btn_dispense_poll.configure(state=tk.DISABLED)

        action_msg = f"Triggering DISPENSE_{test_id}_{qty}..." if trigger else f"Spam polling STATUS_D{test_id} every 1s..."
        self._set_step_state("dispense", "RUNNING", action_msg)
        self._set_status(f"Unit Test Step 2.3: {action_msg}")

        def _worker():
            t0 = time.perf_counter()
            dispense_passed = False
            try:
                if trigger:
                    with self.bus_lock:
                        ok, resp = self.bus.trigger_dispense(test_id, quantity=qty)

                    if not ok:
                        self._log(f"DISPENSE_{test_id}_{qty} failed: {resp}", "FAIL")
                        self.ui_queue.put(("step_detail", "dispense", f"Trigger failed ({resp}). Hand-mark FAIL or Retry."))
                        return

                    self._log(f"Dispense triggered: {resp}. Spam polling STATUS_D{test_id} every 1s...", "INFO")
                    self.ui_queue.put(("step_detail", "dispense", f"{resp} — Motor running, checking status every 1s..."))
                    time.sleep(0.2)
                else:
                    self._log(f"Spam polling STATUS_D{test_id} every 1s (Auto-Pass on DONE)...", "INFO")

                while not self.dispense_stop_event.is_set() and not self.any_stop_event.is_set():
                    with self.bus_lock:
                        q_ok, state_type, raw_resp = self.bus.get_dispenser_status(test_id)
                    elapsed = time.perf_counter() - t0

                    if state_type == "DONE":
                        msg = f"✔ Auto-Passed: {raw_resp} in {elapsed:.1f}s (Target {qty} pills)."
                        self._log(f"Step 2.3 AUTO-PASSED: {raw_resp} ({elapsed:.1f}s)", "PASS")
                        self.ui_queue.put(("step_result", "dispense", "PASS", msg))
                        dispense_passed = True
                        break
                    elif state_type == "ERROR":
                        with self.bus_lock:
                            self.bus.reset_dispenser(test_id)
                        msg = f"Board reported {raw_resp} ({elapsed:.1f}s) — FAIL."
                        self._log(msg, "FAIL")
                        self.ui_queue.put(("step_result", "dispense", "FAIL", msg))
                        break
                    elif state_type == "BUSY":
                        self.ui_queue.put(("step_detail", "dispense", f"⏳ {raw_resp} ({elapsed:.1f}s) — Polling status every 1s..."))
                    else:
                        self._log(f"STATUS_D{test_id} -> {state_type}: {raw_resp} ({elapsed:.1f}s)", "WARN")
                        self.ui_queue.put(("step_detail", "dispense", f"⏳ Status ({state_type}): {raw_resp} ({elapsed:.1f}s) — Polling every 1s..."))

                    # Wait 1.0 second between status checks
                    for _ in range(10):
                        if self.dispense_stop_event.is_set() or self.any_stop_event.is_set():
                            break
                        time.sleep(0.1)
            finally:
                self.ui_queue.put(("dispense_finished", dispense_passed))

        threading.Thread(target=_worker, daemon=True).start()

    def stop_dispense_motor(self):
        self.dispense_stop_event.set()
        if not self.bus.is_connected():
            return
        test_id = self._get_test_id()

        def _worker():
            with self.bus_lock:
                ok, resp = self.bus.reset_dispenser(test_id)
            self._log(f"RESET_D{test_id} -> {resp}", "WARN" if ok else "ERROR")
            self.ui_queue.put(("step_detail", "dispense", f"Motor stopped ({resp}). Hand-mark PASS/FAIL or Retry."))

        threading.Thread(target=_worker, daemon=True).start()

    # ── Step 2.4: Soft / Pin ID Check (Auto-Pass on Match | 1s Poll) ─────────

    def stop_soft_id(self):
        self.soft_id_stop_event.set()
        self._log("Stopping Soft/Pin ID polling...", "WARN")

    def run_step_soft_id(self):
        """Spam read Pin ID every 1s until it matches Hardware ID -> Auto-Pass."""
        if not self._ensure_rs485_connected():
            return
        if self._soft_id_active:
            return
        test_id = self._get_test_id()
        self._soft_id_active = True
        self.soft_id_stop_event.clear()
        self.any_stop_event.clear()
        self.btn_read_id.configure(state=tk.DISABLED)
        if hasattr(self, "btn_stop_soft_id"):
            self.btn_stop_soft_id.configure(state=tk.NORMAL)

        self._set_step_state("soft_id", "RUNNING", f"Spam reading Pin ID on unit {test_id} every 1s...")
        self._set_status(f"Unit Test Step 2.4: Spam reading Pin ID (Target {test_id}) every 1s...")

        def _worker():
            attempt = 0
            try:
                while not self.soft_id_stop_event.is_set() and not self.any_stop_event.is_set():
                    attempt += 1
                    with self.bus_lock:
                        reset_resp = ""
                        # On attempt 1 or every 5th retry, send RESET_D so firmware forces hardware mux refresh
                        if attempt == 1 or attempt % 5 == 0:
                            _, reset_resp = self.bus.reset_dispenser(test_id)
                            time.sleep(0.08)

                        ok_bid, bid_resp = self.bus.get_board_id(test_id)
                        time.sleep(0.05)
                        ok_chk, chk_resp = self.bus.check_id(test_id)

                    pin_id, matched = parse_board_id_from_responses(reset_resp, bid_resp, chk_resp)

                    if pin_id is not None:
                        is_equal = (pin_id == test_id) if matched is None else (matched and pin_id == test_id)
                        if is_equal:
                            chk_line = chk_resp.splitlines()[0] if chk_resp else "MATCH"
                            detail = f"✔ Auto-Passed: Pin ID={pin_id} == Hardware ID={test_id} ({chk_line})"
                            self._log(f"Step 2.4 AUTO-PASSED: Pin ID {pin_id} == Hardware ID {test_id}", "PASS")
                            self.ui_queue.put(("step_result", "soft_id", "PASS", detail))
                            break
                        else:
                            detail = f"⏳ Pin ID={pin_id} != Hardware ID={test_id} (Attempt #{attempt}, polling every 1s...)"
                            if attempt % 3 == 1:
                                self._log(f"Soft/Pin ID: Pin ID {pin_id} != Hardware ID {test_id} (retrying in 1s...)", "WARN")
                            self.ui_queue.put(("step_detail", "soft_id", detail))
                    else:
                        detail = f"⏳ Reading Pin ID: No reply / invalid (Attempt #{attempt}, polling every 1s...)"
                        self.ui_queue.put(("step_detail", "soft_id", detail))

                    # Wait 1.0 second between poll attempts
                    for _ in range(10):
                        if self.soft_id_stop_event.is_set() or self.any_stop_event.is_set():
                            break
                        time.sleep(0.1)
            finally:
                self.ui_queue.put(("soft_id_finished", None))

        threading.Thread(target=_worker, daemon=True).start()

    # ── Hand Marking & Verdict Control ───────────────────────────────────────

    def mark_step_hand(self, step_key: str, verdict: str):
        """Operator hand-marks a step PASS or FAIL and safely releases active hardware."""
        if step_key == "led":
            self.led_stop_event.set()
            if self.bus.is_connected():
                test_id = self._get_test_id()
                threading.Thread(
                    target=lambda: self._safe_release_led(test_id),
                    daemon=True,
                ).start()
        elif step_key == "dispense":
            was_running = self._dispense_active
            self.dispense_stop_event.set()
            if (was_running or verdict == "FAIL") and self.bus.is_connected():
                test_id = self._get_test_id()
                threading.Thread(
                    target=lambda: self._safe_stop_motor(test_id),
                    daemon=True,
                ).start()
        elif step_key == "soft_id":
            self.soft_id_stop_event.set()

        label = STEP_LABELS[step_key]
        msg = f"Operator marked {label} as {verdict}."
        self._set_step_state(step_key, verdict, msg)
        self._log(msg, "PASS" if verdict == "PASS" else "FAIL")

    def _safe_release_led(self, test_id: int):
        with self.bus_lock:
            self.bus.set_led(test_id, "NORMAL")

    def _safe_stop_motor(self, test_id: int):
        with self.bus_lock:
            self.bus.reset_dispenser(test_id)

    def record_and_next_board(self):
        """Save current board QC summary to history and reset wizard for the next board."""
        verdict, tag = compute_overall_verdict(self.step_states)
        incomplete = [STEP_LABELS[k] for k in REQUIRED_STEPS if self.step_states[k] in ("PENDING", "RUNNING")]
        if incomplete:
            proceed = messagebox.askyesno(
                "Incomplete Tests",
                "The following tests are not completed yet:\n  • "
                + "\n  • ".join(incomplete)
                + "\n\nBecause every test must pass to be marked PASS, this board will be recorded as FAIL (Incomplete).\nContinue?",
            )
            if not proceed:
                return
            verdict_short = "✘ FAIL (Incomplete)"
            tag = "FAIL"
        else:
            verdict_short = "✔ PASS" if tag == "PASS" else "✘ FAIL"

        unit_name = self.ent_unit_label.get().strip() or f"Unit-{self.unit_counter:03d}"
        mac = self.last_mac or "-"
        now_str = datetime.now().strftime("%H:%M:%S")

        row_vals = (
            unit_name,
            mac,
            self.step_states["flash"],
            self.step_states["ping"],
            self.step_states["led"],
            self.step_states["dispense"],
            self.step_states["soft_id"],
            verdict_short,
            now_str,
        )
        self.tree_history.insert("", 0, values=row_vals, tags=(tag,))

        self.history_counts["total"] += 1
        if tag == "PASS":
            self.history_counts["pass"] += 1
        else:
            self.history_counts["fail"] += 1
        self._update_history_stats()

        self._log(f"Recorded {unit_name} ({mac}): {verdict_short}", "PASS" if tag == "PASS" else "FAIL")
        self.unit_counter += 1
        self.reset_current_board()

    def reset_current_board(self):
        """Abort any active step and reset all 5 step states for a fresh board."""
        self.abort()
        self.last_mac = ""
        self.lbl_mac_info.configure(text="MAC: -")
        self.ent_unit_label.delete(0, tk.END)
        self.ent_unit_label.insert(0, f"Unit-{self.unit_counter:03d}")

        test_id = self._get_test_id()
        defaults = {
            "flash": f"Ready to flash firmware patched to ID {test_id}.",
            "ping": f"Waiting to ping ID {test_id}...",
            "led": "Cycle all colors & visually verify LED.",
            "dispense": "Trigger dispense & spam poll status every 1s (Auto-Pass on DONE).",
            "soft_id": "Spam reading pin ID every 1s (Auto-Pass when Pin ID == Hardware ID).",
        }
        for key in REQUIRED_STEPS:
            self._set_step_state(key, "PENDING", defaults[key])
        self.lbl_led_swatch.configure(text="  -  ", background="#e0e0e0")
        self._set_status("Unit Test reset for next board.")

    def abort(self):
        """Stop any running flash, LED cycle, dispense polling, or pin ID polling."""
        self.any_stop_event.set()
        self.flash_stop_event.set()
        self.led_stop_event.set()
        self.dispense_stop_event.set()
        self.soft_id_stop_event.set()

    # ── History Table Helpers ────────────────────────────────────────────────

    def _update_history_stats(self):
        c = self.history_counts
        self.lbl_hist_stats.configure(text=f"Tested: {c['total']} | Pass: {c['pass']} | Fail: {c['fail']}")

    def _clear_history(self):
        for item in self.tree_history.get_children():
            self.tree_history.delete(item)
        self.history_counts = {"total": 0, "pass": 0, "fail": 0}
        self._update_history_stats()

    def _export_history_csv(self):
        rows = self.tree_history.get_children()
        if not rows:
            messagebox.showinfo("No Data", "No tested board history to export.")
            return
        filepath = filedialog.asksaveasfilename(
            initialfile="unit_test_results.csv",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            title="Export Unit Test History",
        )
        if filepath:
            cols = [self.tree_history.heading(c)["text"] for c in self.tree_history["columns"]]
            with open(filepath, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(cols)
                for item in rows:
                    writer.writerow(self.tree_history.item(item, "values"))
            messagebox.showinfo("Exported", f"Unit test results exported to:\n{filepath}")

    # ── UI Queue Drainer ─────────────────────────────────────────────────────

    def _process_ui_queue(self):
        while not self.ui_queue.empty():
            msg_type, *args = self.ui_queue.get_nowait()

            if msg_type == "ut_log":
                ts, level, msg = args
                tag = level.upper() if level.upper() in ("TX", "RX", "RETRY", "PASS", "FAIL", "INFO", "WARN", "ERROR") else "INFO"
                self.txt_ut_log.insert(tk.END, f"[{ts}] ", "TIME")
                self.txt_ut_log.insert(tk.END, f"[{level:<5}] {msg}\n", tag)
                self.txt_ut_log.see(tk.END)

            elif msg_type == "step_detail":
                step_key, detail = args
                detail_map = {
                    "flash": self.lbl_flash_detail,
                    "ping": self.lbl_ping_detail,
                    "led": self.lbl_led_detail,
                    "dispense": self.lbl_dispense_detail,
                    "soft_id": self.lbl_soft_id_detail,
                }
                if step_key in detail_map:
                    detail_map[step_key].configure(text=detail)

            elif msg_type == "step_result":
                step_key, state, detail = args
                self._set_step_state(step_key, state, detail)

            elif msg_type == "flash_done":
                ok, detail, mac = args
                self._flash_active = False
                self.btn_flash.configure(state=tk.NORMAL)
                if hasattr(self, "btn_flash_custom"):
                    self.btn_flash_custom.configure(state=tk.NORMAL)
                self.btn_stop_flash.configure(state=tk.DISABLED)
                if hasattr(self, "btn_stop_custom_flash"):
                    self.btn_stop_custom_flash.configure(state=tk.DISABLED)
                if mac:
                    self.last_mac = mac
                    self.lbl_mac_info.configure(text=f"MAC: {mac}")
                self._set_step_state("flash", "PASS" if ok else "FAIL", detail)
                self._set_status("USB Flash complete." if ok else "USB Flash failed.")

            elif msg_type == "custom_flash_detail":
                detail = args[0]
                if hasattr(self, "lbl_custom_flash_detail"):
                    self.lbl_custom_flash_detail.configure(text=detail)

            elif msg_type == "custom_flash_done":
                ok, detail, mac = args
                self._flash_active = False
                self.btn_flash.configure(state=tk.NORMAL)
                if hasattr(self, "btn_flash_custom"):
                    self.btn_flash_custom.configure(state=tk.NORMAL)
                self.btn_stop_flash.configure(state=tk.DISABLED)
                if hasattr(self, "btn_stop_custom_flash"):
                    self.btn_stop_custom_flash.configure(state=tk.DISABLED)
                if mac:
                    self.last_mac = mac
                    self.lbl_mac_info.configure(text=f"MAC: {mac}")
                if hasattr(self, "lbl_custom_flash_detail"):
                    self.lbl_custom_flash_detail.configure(text=detail)
                self._set_status("Custom ID Flash complete." if ok else "Custom ID Flash failed.")

            elif msg_type == "trigger_ping":
                self.run_step_ping()

            elif msg_type == "auto_next_step":
                next_step = args[0] if args else ""
                if self.chk_auto_advance.get() and not self.any_stop_event.is_set():
                    if next_step == "led":
                        self.run_step_led_cycle()
                    elif next_step == "dispense":
                        self.run_step_dispense()
                    elif next_step == "soft_id":
                        self.run_step_soft_id()

            elif msg_type == "led_color_ui":
                col_name, hex_bg, detail = args
                fg = "#ffffff" if col_name in ("BLUE", "PURPLE", "OFF", "RED") else "#000000"
                self.lbl_led_swatch.configure(text=f" {col_name} ", background=hex_bg, foreground=fg)
                self.lbl_led_detail.configure(text=detail)

            elif msg_type == "led_cycle_finished":
                completed_cycle = bool(args[0]) if args else False
                self._led_active = False
                self.btn_led_cycle.configure(state=tk.NORMAL)
                self.btn_led_stop.configure(state=tk.DISABLED)
                if completed_cycle and self.step_states.get("led") == "RUNNING":
                    self._set_step_state("led", "PENDING")
                if completed_cycle and self.chk_auto_advance.get() and not self.any_stop_event.is_set():
                    self.run_step_dispense()

            elif msg_type == "dispense_finished":
                dispense_passed = bool(args[0]) if args else False
                self._dispense_active = False
                self.btn_dispense_run.configure(state=tk.NORMAL)
                if hasattr(self, "btn_dispense_poll"):
                    self.btn_dispense_poll.configure(state=tk.NORMAL)
                if dispense_passed and self.chk_auto_advance.get() and not self.any_stop_event.is_set():
                    self.run_step_soft_id()

            elif msg_type == "soft_id_finished":
                self._soft_id_active = False
                self.btn_read_id.configure(state=tk.NORMAL)
                if hasattr(self, "btn_stop_soft_id"):
                    self.btn_stop_soft_id.configure(state=tk.DISABLED)

        self.after(50, self._process_ui_queue)
