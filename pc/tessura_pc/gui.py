"""Tessura Windows PC Companion — Clean, Modern, Flat Desktop UI (Zero Glow / Zero Neon).

Design principles:
  - Strictly focused on receiving, verifying, speed-testing, and extracting multi-part archives from Android
    (NO download manager clutter on PC).
  - Crisp matte zinc/slate dark neutral palette (`#111315` surface, `#181B1F` cards, `#2A2F36` 1px borders,
    `#ECEFF4` typography, `#3B82F6` solid flat primary buttons — zero drop-shadows, zero neon/glow).
  - Connection Mode Selector:
      1. **USB Cable**: Checks ADB & USB Debugging state, sets up `adb reverse`, and shows
         **Test USB Send Speed** button (only runs when clicked; estimated speed hidden until requested).
      2. **Local Network (Wi-Fi / LAN)**: Opens / expands the dedicated **LAN Connect QR Code Window**
         for mobile pairing, and shows **Check Estimated Speed** (estimated speed is ONLY displayed
         when the user asks for LAN connect & clicks **Check Estimated Speed**).
  - Archive Password input on PC (works alongside or overrides password entered on Mobile).
  - Corrupt Part Repair Banner & Actions:
      If extraction reports a broken volume (e.g. `eldenringpart05.rar: Checksum error`), PC highlights the
      exact broken volume with a **Delete & Request Resend** action that removes the corrupt file on PC so
      Android resends ONLY that volume and automatically re-runs extraction.
"""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Dict, Optional

from .network_qr import PairingInfo, build_pairing_info, encode_qr_matrix
from .receiver_server import ReceiverServer, ReceiverState
from .usb_bridge import SpeedTestResult, UsbBridge


# Matte Flat Neutral Palette (Zero Glow, Zero Gradients)
BG_ROOT = "#111315"
BG_PANEL = "#181B1F"
BG_INPUT = "#121518"
BORDER = "#2A2F36"
TEXT_PRIMARY = "#ECEFF4"
TEXT_MUTED = "#949BA4"
ACCENT = "#2563EB"
ACCENT_ACTIVE = "#1D4ED8"
SUCCESS = "#16A34A"
WARNING = "#D97706"
DANGER = "#DC2626"

FONT_SANS = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
FONT_TITLE = ("Segoe UI", 13, "bold")
FONT_MONO = ("Consolas", 9)


def _format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    val = float(num_bytes)
    for unit in ("KB", "MB", "GB", "TB"):
        val /= 1024.0
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}"
    return f"{val:.2f} TB"


class LanQrConnectWindow(tk.Toplevel):
    """Dedicated flat QR pairing window for Local Network Connect + on-demand Check Estimated Speed."""

    def __init__(
        self,
        master: tk.Misc,
        pairing: PairingInfo,
        state: ReceiverState,
    ) -> None:
        super().__init__(master)
        self.title("Tessura — Local Network Connect")
        self.configure(bg=BG_ROOT)
        self.resizable(False, False)
        self.pairing = pairing
        self.state = state
        self._speed_visible = False

        container = tk.Frame(self, bg=BG_ROOT, padx=24, pady=20)
        container.pack(fill="both", expand=True)

        tk.Label(
            container,
            text="Connect Mobile via Local Network",
            font=FONT_TITLE,
            fg=TEXT_PRIMARY,
            bg=BG_ROOT,
            anchor="w",
        ).pack(fill="x")

        tk.Label(
            container,
            text="Scan this QR code in the Tessura Android app while on the same Wi-Fi / LAN.",
            font=FONT_SANS,
            fg=TEXT_MUTED,
            bg=BG_ROOT,
            anchor="w",
            pady=4,
        ).pack(fill="x")

        qr_card = tk.Frame(
            container,
            bg=BG_PANEL,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=18,
            pady=18,
        )
        qr_card.pack(pady=12)

        matrix = encode_qr_matrix(pairing.to_json())
        mod_count = len(matrix)
        scale = max(4, min(7, 240 // max(mod_count, 1)))
        canvas_px = mod_count * scale

        canvas = tk.Canvas(
            qr_card,
            width=canvas_px,
            height=canvas_px,
            bg="#FFFFFF",
            highlightthickness=0,
            bd=0,
        )
        canvas.pack()
        for r, row in enumerate(matrix):
            for c, dark in enumerate(row):
                if dark:
                    x0, y0 = c * scale, r * scale
                    canvas.create_rectangle(x0, y0, x0 + scale, y0 + scale, fill="#000000", outline="")

        meta_frame = tk.Frame(container, bg=BG_PANEL, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=10)
        meta_frame.pack(fill="x", pady=(4, 12))

        self._kv_row(meta_frame, "PC Host", f"{pairing.host}:{pairing.port}")
        self._kv_row(meta_frame, "PC Name", pairing.pc_name)
        self._kv_row(meta_frame, "Pair Key", pairing.token[:8] + "…" + pairing.token[-8:])

        # On-demand Check Estimated Speed button (speed row stays hidden until user explicitly clicks!)
        btn_row = tk.Frame(container, bg=BG_ROOT)
        btn_row.pack(fill="x")

        self.check_speed_btn = tk.Button(
            btn_row,
            text="Check Estimated Speed",
            font=FONT_BOLD,
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground=ACCENT_ACTIVE,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=14,
            pady=8,
            cursor="hand2",
            command=self._on_check_lan_speed,
        )
        self.check_speed_btn.pack(side="left")

        tk.Button(
            btn_row,
            text="Close",
            font=FONT_SANS,
            bg=BG_PANEL,
            fg=TEXT_PRIMARY,
            activebackground=BORDER,
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=14,
            pady=8,
            command=self.destroy,
        ).pack(side="right")

        # Hidden until user clicks "Check Estimated Speed"
        self.speed_result_frame = tk.Frame(
            container,
            bg=BG_PANEL,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        self.speed_label_var = tk.StringVar(value="")
        tk.Label(
            self.speed_result_frame,
            textvariable=self.speed_label_var,
            font=FONT_SANS,
            fg=TEXT_PRIMARY,
            bg=BG_PANEL,
            justify="left",
            anchor="w",
            wraplength=360,
        ).pack(fill="x")

    @staticmethod
    def _kv_row(parent: tk.Misc, key: str, val: str) -> None:
        row = tk.Frame(parent, bg=BG_PANEL)
        row.pack(fill="x", pady=2)
        tk.Label(row, text=key, font=FONT_SANS, fg=TEXT_MUTED, bg=BG_PANEL, width=10, anchor="w").pack(side="left")
        tk.Label(row, text=val, font=FONT_MONO, fg=TEXT_PRIMARY, bg=BG_PANEL, anchor="w").pack(side="left")

    def _on_check_lan_speed(self) -> None:
        if not self._speed_visible:
            self.speed_result_frame.pack(fill="x", pady=(12, 0))
            self._speed_visible = True

        if self.state.last_lan_speed_mb_s is not None:
            mb_s = self.state.last_lan_speed_mb_s
            mbps = round(mb_s * 8.0, 1)
            eta_10gb = round((10 * 1024) / max(mb_s, 0.1))
            self.speed_label_var.set(
                f"Estimated LAN Speed: {mb_s:.2f} MB/s ({mbps:.1f} Mbps)\n"
                f"Est. 10 GB archive transfer: ~{eta_10gb // 60}m {eta_10gb % 60}s"
            )
            return

        self.check_speed_btn.configure(state="disabled", text="Measuring…")
        self.speed_label_var.set("Running local network interface throughput check…")

        def worker() -> None:
            import time
            import urllib.request

            url = f"http://127.0.0.1:{self.pairing.port}/api/v1/speedtest/download?bytes=16777216"
            req = urllib.request.Request(url, headers={"X-Tessura-Token": self.pairing.token})
            try:
                t0 = time.perf_counter()
                with urllib.request.urlopen(req, timeout=15) as resp:
                    total = 0
                    while True:
                        buf = resp.read(262_144)
                        if not buf:
                            break
                        total += len(buf)
                elapsed = max(time.perf_counter() - t0, 0.001)
                loop_mb_s = (total / (1024 * 1024)) / elapsed
                msg = (
                    f"Receiver pipeline ready ({loop_mb_s:.0f} MB/s ceiling). "
                    "Tap 'Check Estimated Speed' on your paired phone or keep this window open "
                    "during phone probe to measure exact end-to-end Wi-Fi link speed."
                )
            except Exception as exc:
                msg = f"Speed check failed: {exc}"

            self.after(0, lambda: self._finish_lan_probe(msg))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_lan_probe(self, message: str) -> None:
        if not self.winfo_exists():
            return
        self.check_speed_btn.configure(state="normal", text="Check Estimated Speed")
        if self.state.last_lan_speed_mb_s is not None:
            mb_s = self.state.last_lan_speed_mb_s
            self.speed_label_var.set(f"Estimated LAN Speed: {mb_s:.2f} MB/s ({mb_s * 8:.1f} Mbps)")
        else:
            self.speed_label_var.set(message)

    def update_from_phone_probe(self, mb_s: float) -> None:
        if not self.winfo_exists():
            return
        if not self._speed_visible:
            self.speed_result_frame.pack(fill="x", pady=(12, 0))
            self._speed_visible = True
        eta_10gb = int((10 * 1024) / max(mb_s, 0.1))
        self.speed_label_var.set(
            f"Estimated LAN Speed: {mb_s:.2f} MB/s ({mb_s * 8:.1f} Mbps)\n"
            f"Est. 10 GB archive transfer: ~{eta_10gb // 60}m {eta_10gb % 60}s"
        )


class TessuraPcApp:
    """Main Windows PC Receiver, Verifier & Multi-Part Archive Extractor Window."""

    def __init__(
        self,
        staging_root: Optional[Path] = None,
        extract_root: Optional[Path] = None,
        port: int = 54820,
    ) -> None:
        default_base = Path.home() / "Downloads" / "Tessura"
        self.staging_root = staging_root or (default_base / "Staging")
        self.extract_root = extract_root or (default_base / "Extracted")
        from .main import resolve_tools_dir
        self.tools_dir = resolve_tools_dir()
        self.port = port

        self.events: "queue.Queue[tuple[str, Dict[str, Any]]]" = queue.Queue()
        self.pairing = build_pairing_info(port=self.port)
        self.state = ReceiverState(
            staging_root=self.staging_root,
            extract_root=self.extract_root,
            pairing_token=self.pairing.token,
            tools_dir=self.tools_dir,
            on_event=lambda etype, payload: self.events.put((etype, payload)),
        )
        self.server = ReceiverServer(self.state, host="0.0.0.0", port=self.port)
        self.usb_bridge = UsbBridge(tools_dir=self.tools_dir, port=self.port)

        self.root = tk.Tk()
        self.root.title("Tessura PC — Receive, Verify & Extract")
        self.root.geometry("960x680")
        self.root.minsize(860, 600)
        self.root.configure(bg=BG_ROOT)

        self._qr_window: Optional[LanQrConnectWindow] = None
        self._selected_batch_id: Optional[str] = None
        self._connection_mode = tk.StringVar(value="USB")
        self._password_var = tk.StringVar(value="")
        self._usb_status_var = tk.StringVar(
            value="Connect Android via USB cable (enable USB Debugging in Developer Options)."
        )
        self._usb_speed_var = tk.StringVar(value="")
        self._usb_speed_shown = False
        self._corrupt_banner_var = tk.StringVar(value="")

        self._configure_ttk_styles()
        self._build_layout()

    def _configure_ttk_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Tessura.Treeview",
            background=BG_PANEL,
            foreground=TEXT_PRIMARY,
            fieldbackground=BG_PANEL,
            borderwidth=0,
            rowheight=28,
            font=FONT_SANS,
        )
        style.configure(
            "Tessura.Treeview.Heading",
            background="#20242A",
            foreground=TEXT_MUTED,
            relief="flat",
            font=FONT_BOLD,
        )
        style.map(
            "Tessura.Treeview",
            background=[("selected", "#263449")],
            foreground=[("selected", "#FFFFFF")],
        )

    def _build_layout(self) -> None:
        # Header bar
        header = tk.Frame(self.root, bg=BG_PANEL, highlightbackground=BORDER, highlightthickness=1, padx=20, pady=14)
        header.pack(fill="x")

        title_col = tk.Frame(header, bg=BG_PANEL)
        title_col.pack(side="left")
        tk.Label(title_col, text="Tessura", font=("Segoe UI", 15, "bold"), fg=TEXT_PRIMARY, bg=BG_PANEL).pack(anchor="w")
        tk.Label(
            title_col,
            text="Receive, Checksum-Verify & Extract Multi-Part Archives from Mobile",
            font=FONT_SANS,
            fg=TEXT_MUTED,
            bg=BG_PANEL,
        ).pack(anchor="w")

        mode_bar = tk.Frame(header, bg=BG_PANEL)
        mode_bar.pack(side="right")

        self.btn_mode_usb = tk.Button(
            mode_bar,
            text="USB Cable",
            font=FONT_BOLD,
            bg=ACCENT,
            fg="#FFFFFF",
            relief="flat",
            bd=0,
            padx=14,
            pady=7,
            cursor="hand2",
            command=self._select_usb_mode,
        )
        self.btn_mode_usb.pack(side="left", padx=(0, 8))

        self.btn_mode_lan = tk.Button(
            mode_bar,
            text="Local Network (QR Connect)",
            font=FONT_BOLD,
            bg="#23272E",
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=14,
            pady=7,
            cursor="hand2",
            command=self._select_lan_mode,
        )
        self.btn_mode_lan.pack(side="left")

        # Body container
        body = tk.Frame(self.root, bg=BG_ROOT, padx=20, pady=16)
        body.pack(fill="both", expand=True)

        # Connection panel (switches between USB controls & LAN summary; speeds ONLY appear on explicit click)
        self.conn_card = tk.Frame(body, bg=BG_PANEL, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=12)
        self.conn_card.pack(fill="x", pady=(0, 12))

        self.usb_controls_frame = tk.Frame(self.conn_card, bg=BG_PANEL)
        self.usb_controls_frame.pack(fill="x")

        usb_top = tk.Frame(self.usb_controls_frame, bg=BG_PANEL)
        usb_top.pack(fill="x")
        tk.Label(
            usb_top,
            textvariable=self._usb_status_var,
            font=FONT_SANS,
            fg=TEXT_PRIMARY,
            bg=BG_PANEL,
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        tk.Button(
            usb_top,
            text="Check USB & Enable Tunnel",
            font=FONT_SANS,
            bg="#23272E",
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=12,
            pady=6,
            cursor="hand2",
            command=self._check_usb_status,
        ).pack(side="right", padx=(8, 0))

        self.btn_usb_speed = tk.Button(
            usb_top,
            text="Test USB Send Speed",
            font=FONT_BOLD,
            bg=ACCENT,
            fg="#FFFFFF",
            relief="flat",
            bd=0,
            padx=12,
            pady=6,
            cursor="hand2",
            command=self._run_usb_speed_test,
        )
        self.btn_usb_speed.pack(side="right")

        # Hidden until user clicks "Test USB Send Speed"
        self.usb_speed_label = tk.Label(
            self.usb_controls_frame,
            textvariable=self._usb_speed_var,
            font=FONT_MONO,
            fg=TEXT_MUTED,
            bg=BG_PANEL,
            anchor="w",
            pady=4,
        )

        # Directories & Optional PC Archive Password row
        cfg_card = tk.Frame(body, bg=BG_PANEL, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=12)
        cfg_card.pack(fill="x", pady=(0, 12))

        dir_row = tk.Frame(cfg_card, bg=BG_PANEL)
        dir_row.pack(fill="x", pady=(0, 8))
        tk.Label(dir_row, text="Extract To:", font=FONT_SANS, fg=TEXT_MUTED, bg=BG_PANEL, width=12, anchor="w").pack(side="left")
        self.extract_dir_var = tk.StringVar(value=str(self.extract_root))
        tk.Entry(
            dir_row,
            textvariable=self.extract_dir_var,
            font=FONT_MONO,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            highlightbackground=BORDER,
            highlightthickness=1,
        ).pack(side="left", fill="x", expand=True, padx=8, ipady=4)
        tk.Button(
            dir_row,
            text="Browse",
            font=FONT_SANS,
            bg="#23272E",
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=12,
            pady=4,
            command=self._choose_extract_dir,
        ).pack(side="right")

        pw_row = tk.Frame(cfg_card, bg=BG_PANEL)
        pw_row.pack(fill="x")
        tk.Label(
            pw_row,
            text="Archive Password:",
            font=FONT_SANS,
            fg=TEXT_MUTED,
            bg=BG_PANEL,
            width=15,
            anchor="w",
        ).pack(side="left")
        tk.Entry(
            pw_row,
            textvariable=self._password_var,
            show="•",
            font=FONT_MONO,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            highlightbackground=BORDER,
            highlightthickness=1,
            width=28,
        ).pack(side="left", padx=(0, 10), ipady=4)
        tk.Label(
            pw_row,
            text="(Enter on Mobile OR here on PC if archive is encrypted)",
            font=FONT_SANS,
            fg=TEXT_MUTED,
            bg=BG_PANEL,
        ).pack(side="left")

        tk.Button(
            pw_row,
            text="Extract / Retry Extraction",
            font=FONT_BOLD,
            bg=ACCENT,
            fg="#FFFFFF",
            relief="flat",
            bd=0,
            padx=14,
            pady=5,
            cursor="hand2",
            command=self._manual_extract_selected,
        ).pack(side="right")

        # Corrupt volume repair banner (shown automatically if checksum/CRC fails on any volume, e.g. eldenringpart05.rar)
        self.corrupt_banner = tk.Frame(
            body,
            bg="#2A1618",
            highlightbackground=DANGER,
            highlightthickness=1,
            padx=14,
            pady=10,
        )
        tk.Label(
            self.corrupt_banner,
            textvariable=self._corrupt_banner_var,
            font=FONT_BOLD,
            fg="#FCA5A5",
            bg="#2A1618",
            anchor="w",
            justify="left",
        ).pack(side="left", fill="x", expand=True)
        tk.Button(
            self.corrupt_banner,
            text="Delete Corrupt Part on PC & Mark for Resend",
            font=FONT_BOLD,
            bg=DANGER,
            fg="#FFFFFF",
            relief="flat",
            bd=0,
            padx=12,
            pady=6,
            cursor="hand2",
            command=self._delete_corrupt_parts_and_request_resend,
        ).pack(side="right", padx=(12, 0))

        # Action bar for Stop / Remove from List / Delete Staged File(s) on PC
        actions_bar = tk.Frame(body, bg=BG_ROOT)
        actions_bar.pack(fill="x", pady=(0, 8))

        tk.Button(
            actions_bar,
            text="Stop",
            font=FONT_BOLD,
            bg="#23272E",
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            command=self._stop_selected_or_active,
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            actions_bar,
            text="Remove from List",
            font=FONT_SANS,
            bg="#23272E",
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            command=lambda: self._remove_or_delete_selected(delete_disk=False),
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            actions_bar,
            text="Delete File on PC",
            font=FONT_BOLD,
            bg=DANGER,
            fg="#FFFFFF",
            relief="flat",
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            command=lambda: self._remove_or_delete_selected(delete_disk=True),
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            actions_bar,
            text="Clear All",
            font=FONT_SANS,
            bg="#23272E",
            fg=TEXT_MUTED,
            relief="flat",
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            command=self._clear_all_prompt,
        ).pack(side="right")

        # Received Multi-Part Volumes Table
        table_frame = tk.Frame(body, bg=BG_PANEL, highlightbackground=BORDER, highlightthickness=1)
        table_frame.pack(fill="both", expand=True, pady=(0, 10))

        columns = ("group", "part_name", "size", "received", "status", "detail")
        self.tree = ttk.Treeview(
            table_frame,
            columns=columns,
            show="headings",
            style="Tessura.Treeview",
        )
        self.tree.heading("group", text="Archive Group")
        self.tree.heading("part_name", text="Part Filename")
        self.tree.heading("size", text="Total Size")
        self.tree.heading("received", text="Received")
        self.tree.heading("status", text="Verify / Extract Status")
        self.tree.heading("detail", text="Checksum / Notes")

        self.tree.column("group", width=130, anchor="w")
        self.tree.column("part_name", width=210, anchor="w")
        self.tree.column("size", width=95, anchor="e")
        self.tree.column("received", width=95, anchor="e")
        self.tree.column("status", width=140, anchor="center")
        self.tree.column("detail", width=240, anchor="w")
        self.tree.pack(fill="both", expand=True)

        # Status log footer
        self.footer_var = tk.StringVar(value="Receiver listening on port 54820. Ready for mobile transfer.")
        tk.Label(
            body,
            textvariable=self.footer_var,
            font=FONT_MONO,
            fg=TEXT_MUTED,
            bg=BG_ROOT,
            anchor="w",
        ).pack(fill="x")

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _select_usb_mode(self) -> None:
        self._connection_mode.set("USB")
        self.btn_mode_usb.configure(bg=ACCENT, fg="#FFFFFF")
        self.btn_mode_lan.configure(bg="#23272E", fg=TEXT_PRIMARY)
        self._check_usb_status()

    def _select_lan_mode(self) -> None:
        self._connection_mode.set("LAN")
        self.btn_mode_lan.configure(bg=ACCENT, fg="#FFFFFF")
        self.btn_mode_usb.configure(bg="#23272E", fg=TEXT_PRIMARY)
        if self._qr_window is None or not self._qr_window.winfo_exists():
            self._qr_window = LanQrConnectWindow(self.root, self.pairing, self.state)
        else:
            self._qr_window.lift()
            self._qr_window.focus_force()

    def _check_usb_status(self) -> None:
        def worker() -> None:
            st = self.usb_bridge.check_status(setup_reverse=True)
            self.root.after(0, lambda: self._usb_status_var.set(st.guidance_message))

        threading.Thread(target=worker, daemon=True).start()

    def _run_usb_speed_test(self) -> None:
        """Runs ONLY when the user explicitly clicks 'Test USB Send Speed'."""
        if not self._usb_speed_shown:
            self.usb_speed_label.pack(fill="x")
            self._usb_speed_shown = True
        self.btn_usb_speed.configure(state="disabled", text="Testing USB…")
        self._usb_speed_var.set("Testing real USB cable send speed over ADB…")

        def worker() -> None:
            res: SpeedTestResult = self.usb_bridge.run_usb_speed_test(probe_size_mb=24)
            self.root.after(0, lambda: self._finish_usb_speed_test(res))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_usb_speed_test(self, res: SpeedTestResult) -> None:
        self.btn_usb_speed.configure(state="normal", text="Test USB Send Speed")
        if res.success:
            eta_10gb = int((10 * 1024) / max(res.megabytes_per_sec, 0.1))
            self._usb_speed_var.set(
                f"Estimated USB Send Speed: {res.megabytes_per_sec:.2f} MB/s ({res.megabits_per_sec:.1f} Mbps) "
                f"— Est. 10 GB archive: ~{eta_10gb // 60}m {eta_10gb % 60}s"
            )
        else:
            self._usb_speed_var.set(f"USB Speed Test: {res.error}")

    def _choose_extract_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=str(self.extract_root))
        if chosen:
            p = Path(chosen)
            self.extract_root = p
            self.state.extract_root = p
            self.extract_dir_var.set(str(p))

    def _manual_extract_selected(self) -> None:
        bid = self._selected_batch_id
        if not bid:
            with self.state.lock:
                if self.state.batches:
                    bid = next(reversed(self.state.batches))
        if not bid:
            messagebox.showinfo("Tessura", "No received archive batch to extract yet.")
            return
        pw = self._password_var.get().strip() or None
        self.footer_var.set(f"Extracting batch {bid}…")

        def worker() -> None:
            self.state.run_extraction(bid, password_override=pw)

        threading.Thread(target=worker, daemon=True).start()

    def _delete_corrupt_parts_and_request_resend(self) -> None:
        bid = self._selected_batch_id
        if not bid:
            return
        with self.state.lock:
            batch = self.state.batches.get(bid)
        if not batch:
            return
        corrupt_list = list(batch.corrupt_parts)
        for pname in corrupt_list:
            self.state.delete_corrupt_part_on_pc(bid, pname)
        self.corrupt_banner.pack_forget()
        self.footer_var.set(
            f"Deleted broken volume(s) {', '.join(corrupt_list)} on PC. "
            "Mobile app can now resend only those parts and auto-extract."
        )
        self._refresh_table()

    def _stop_selected_or_active(self) -> None:
        self.state.stop_active_batch(self._selected_batch_id)
        self.footer_var.set("Stopped active extraction / transfer on PC.")
        self._refresh_table()

    def _remove_or_delete_selected(self, delete_disk: bool) -> None:
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("Tessura", "Select one or more rows in the table first.")
            return
        if delete_disk:
            ok = messagebox.askyesno(
                "Delete Staged File(s) on PC",
                f"Delete {len(selection)} selected part file(s) from PC disk and remove from the list?",
            )
            if not ok:
                return
        for iid in selection:
            if "::" in iid:
                bid, pname = iid.split("::", 1)
                self.state.remove_or_delete_part(bid, pname, delete_file_on_disk=delete_disk)
        self._refresh_table()
        self.footer_var.set(
            "Deleted selected file(s) from PC disk." if delete_disk else "Removed selected row(s) from list."
        )

    def _clear_all_prompt(self) -> None:
        answer = messagebox.askyesnocancel(
            "Clear All Items",
            "Delete all staged archive part files from PC disk as well?\n\n"
            "Yes = Delete staged files & clear list\n"
            "No = Remove from list only (keep files on disk)\n"
            "Cancel = Do nothing",
        )
        if answer is None:
            return
        removed = self.state.clear_all_batches(delete_files_on_disk=bool(answer))
        self.corrupt_banner.pack_forget()
        self._refresh_table()
        self.footer_var.set(f"Cleared {removed} item(s).")

    def _poll_events(self) -> None:
        updated = False
        while True:
            try:
                etype, payload = self.events.get_nowait()
            except queue.Empty:
                break
            updated = True
            if etype == "speedtest_completed" and "megabytes_per_sec" in payload:
                if self._qr_window is not None and self._qr_window.winfo_exists():
                    self._qr_window.update_from_phone_probe(float(payload["megabytes_per_sec"]))
            elif etype == "batch_created":
                self._selected_batch_id = payload.get("batch_id")
                self.footer_var.set(
                    f"Receiving '{payload.get('group_name')}' ({len(payload.get('parts', []))} parts, "
                    f"mode={payload.get('transfer_action')})…"
                )
            elif etype == "extraction_finished":
                status = payload.get("status")
                group = payload.get("group_name")
                corrupt = payload.get("corrupt_parts") or []
                if status == "EXTRACTED":
                    self.corrupt_banner.pack_forget()
                    self.footer_var.set(f"Extracted '{group}' cleanly to {payload.get('extract_dir')}.")
                elif status == "CORRUPT_PARTS" and corrupt:
                    self._selected_batch_id = payload.get("batch_id")
                    self._corrupt_banner_var.set(
                        f"Checksum / CRC error in {', '.join(corrupt)} — "
                        "Delete broken part on PC & resend only that part from Mobile."
                    )
                    self.corrupt_banner.pack(fill="x", pady=(0, 10), before=self.tree.master)
                    self.footer_var.set(payload.get("error_detail") or "Corrupt volume detected.")
                elif status in ("PASSWORD_REQUIRED", "WRONG_PASSWORD"):
                    self.footer_var.set(
                        f"Archive '{group}' requires a valid password. Enter it above on PC or on Mobile and click Extract."
                    )

        if updated:
            self._refresh_table()
        self.root.after(250, self._poll_events)

    def _refresh_table(self) -> None:
        self.tree.delete(*self.tree.get_children())
        with self.state.lock:
            batches = list(self.state.batches.values())
        for b in batches:
            snap = b.to_dict()
            for p in snap["parts"]:
                detail = p["error_detail"] or (
                    f"SHA-256: {p['actual_sha256'][:14]}…" if p["actual_sha256"] else "Waiting"
                )
                row_id = f"{snap['batch_id']}::{p['part_name']}"
                self.tree.insert(
                    "",
                    "end",
                    iid=row_id,
                    values=(
                        snap["group_name"],
                        p["part_name"],
                        _format_bytes(p["size_bytes"]),
                        _format_bytes(p["received_bytes"]),
                        p["status"] if snap["status"] != "EXTRACTED" else "EXTRACTED",
                        detail,
                    ),
                )

    def run(self) -> None:
        bound = self.server.start()
        if bound != self.port:
            self.port = bound
            self.pairing = build_pairing_info(port=bound, token=self.pairing.token)
        self._check_usb_status()
        self.root.after(250, self._poll_events)
        try:
            self.root.mainloop()
        finally:
            self.server.stop()
