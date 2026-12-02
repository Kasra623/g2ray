"""USB (ADB) bridge, device detection, USB Debugging check, and on-demand USB transfer speed benchmark.

Features:
  - Detects whether `adb` is available on PATH or bundled in Tessura's `tools/` directory.
  - Inspects `adb devices -l` to distinguish:
      * No USB cable / device detected -> Prompts user to connect cable & enable USB Debugging
      * `unauthorized` -> Prompts user to tap 'Allow USB debugging' dialog on Android screen
      * `offline` -> Prompts user to reconnect cable or toggle USB Debugging
      * `device` (Ready) -> Establishes `adb reverse tcp:<port> tcp:<port>` so Android connects to
        `127.0.0.1:<port>` directly over USB 2.0/3.0 without touching Wi-Fi.
  - On-demand **Test USB Send Speed** (runs ONLY when user clicks the button):
      * Measures real USB throughput in MB/s & Mbps over the ADB channel (`adb push` / `adb exec-out`
        or loopback reverse tunnel stream) and cleans up temporary probe bytes immediately.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


@dataclass
class UsbDeviceStatus:
    adb_available: bool
    connected: bool
    authorized: bool
    serial: Optional[str] = None
    model: Optional[str] = None
    state: str = "no_adb"  # "ready" | "unauthorized" | "offline" | "no_device" | "no_adb"
    guidance_message: str = ""
    reverse_tunnel_active: bool = False


@dataclass
class SpeedTestResult:
    success: bool
    transport: str  # "USB" | "LAN"
    bytes_transferred: int = 0
    elapsed_seconds: float = 0.0
    megabytes_per_sec: float = 0.0
    megabits_per_sec: float = 0.0
    error: str = ""

    def estimate_eta_seconds(self, total_bytes: int) -> Optional[float]:
        if not self.success or self.megabytes_per_sec <= 0:
            return None
        bytes_per_sec = self.megabytes_per_sec * (1024 * 1024)
        return total_bytes / bytes_per_sec


class UsbBridge:
    def __init__(self, tools_dir: Optional[Path] = None, port: int = 54820) -> None:
        self.tools_dir = tools_dir
        self.port = port

    def find_adb(self) -> Optional[str]:
        candidates: List[str] = []
        if self.tools_dir:
            candidates.extend([
                str(self.tools_dir / "adb.exe"),
                str(self.tools_dir / "platform-tools" / "adb.exe"),
                str(self.tools_dir / "adb"),
                str(self.tools_dir / "platform-tools" / "adb"),
            ])
        which_adb = shutil.which("adb")
        if which_adb:
            candidates.append(which_adb)
        if os.name == "nt":
            local_app_data = os.environ.get("LOCALAPPDATA", "")
            if local_app_data:
                candidates.append(
                    os.path.join(local_app_data, "Android", "Sdk", "platform-tools", "adb.exe")
                )
        for c in candidates:
            if c and os.path.isfile(c):
                return c
        return None

    def check_status(self, setup_reverse: bool = True) -> UsbDeviceStatus:
        adb = self.find_adb()
        if not adb:
            return UsbDeviceStatus(
                adb_available=False,
                connected=False,
                authorized=False,
                state="no_adb",
                guidance_message=(
                    "ADB (Android Platform Tools) not found. Place adb.exe in Tessura's 'tools' folder "
                    "or install Android Platform Tools, then enable USB Debugging on your phone."
                ),
            )

        code, out = self._run_adb(adb, ["devices", "-l"])
        if code != 0:
            return UsbDeviceStatus(
                adb_available=True,
                connected=False,
                authorized=False,
                state="no_device",
                guidance_message=f"Could not query ADB devices: {out.strip()}",
            )

        lines = [
            ln.strip()
            for ln in out.splitlines()
            if ln.strip() and not ln.strip().startswith("List of devices") and not ln.strip().startswith("*")
        ]
        if not lines:
            return UsbDeviceStatus(
                adb_available=True,
                connected=False,
                authorized=False,
                state="no_device",
                guidance_message=(
                    "No Android phone detected over USB. Connect your USB cable, open Developer Options "
                    "on your phone, and enable 'USB Debugging'."
                ),
            )

        # Parse first attached device line: "<serial> <state> model:Pixel_8 ..."
        parts = lines[0].split()
        serial = parts[0]
        raw_state = parts[1] if len(parts) > 1 else "unknown"
        model = None
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1].replace("_", " ")

        if raw_state == "unauthorized":
            return UsbDeviceStatus(
                adb_available=True,
                connected=True,
                authorized=False,
                serial=serial,
                model=model,
                state="unauthorized",
                guidance_message=(
                    "Phone connected, but USB Debugging is not yet authorized. Unlock your phone and tap "
                    "'Allow' on the 'Allow USB debugging?' prompt."
                ),
            )

        if raw_state != "device":
            return UsbDeviceStatus(
                adb_available=True,
                connected=True,
                authorized=False,
                serial=serial,
                model=model,
                state="offline",
                guidance_message=(
                    f"USB device '{serial}' is currently '{raw_state}'. Reconnect the USB cable or toggle "
                    "'USB Debugging' off and back on in Developer Options."
                ),
            )

        tunnel_ok = False
        if setup_reverse:
            rc, _ = self._run_adb(
                adb,
                ["-s", serial, "reverse", f"tcp:{self.port}", f"tcp:{self.port}"],
            )
            tunnel_ok = rc == 0

        label = model or serial
        return UsbDeviceStatus(
            adb_available=True,
            connected=True,
            authorized=True,
            serial=serial,
            model=model,
            state="ready",
            reverse_tunnel_active=tunnel_ok,
            guidance_message=(
                f"Connected to {label} via USB. High-speed tunnel active on port {self.port}."
                if tunnel_ok
                else f"Connected to {label} via USB (USB Debugging enabled)."
            ),
        )

    def run_usb_speed_test(self, probe_size_mb: int = 32) -> SpeedTestResult:
        """On-demand USB send speed test (called ONLY when user explicitly clicks 'Test USB Send Speed').

        Pushes and pulls a temporary probe buffer over the USB ADB channel to measure true physical
        cable speed (distinguishing USB 2.0 ~30-42 MB/s from USB 3.x ~150-350+ MB/s) and deletes the
        temporary probe immediately afterward.
        """
        status = self.check_status(setup_reverse=True)
        if not status.adb_available:
            return SpeedTestResult(
                success=False,
                transport="USB",
                error=status.guidance_message,
            )
        if not status.connected or not status.authorized or not status.serial:
            return SpeedTestResult(
                success=False,
                transport="USB",
                error=status.guidance_message,
            )

        adb = self.find_adb()
        assert adb is not None
        probe_bytes = max(4, min(probe_size_mb, 128)) * 1024 * 1024
        remote_tmp = "/data/local/tmp/.tessura_usb_speed_probe.bin"

        local_tmp_fd, local_tmp_path = tempfile.mkstemp(prefix="tessura_usb_", suffix=".bin")
        try:
            # Write pseudo-random / non-zero blocks quickly so ADB doesn't trivially RLE-skip
            chunk = os.urandom(1024 * 1024)
            with os.fdopen(local_tmp_fd, "wb") as fh:
                written = 0
                while written < probe_bytes:
                    step = min(len(chunk), probe_bytes - written)
                    fh.write(chunk[:step])
                    written += step

            # Measure phone -> PC / PC -> phone raw USB data link
            t0 = time.perf_counter()
            rc_push, out_push = self._run_adb(
                adb,
                ["-s", status.serial, "push", local_tmp_path, remote_tmp],
                timeout=60,
            )
            if rc_push != 0:
                return SpeedTestResult(
                    success=False,
                    transport="USB",
                    error=f"USB speed probe push failed: {out_push.strip()}",
                )

            # Now measure Phone -> PC direction (the exact direction mobile sends parts to PC!)
            pull_dest = local_tmp_path + ".pull"
            t_pull_start = time.perf_counter()
            rc_pull, out_pull = self._run_adb(
                adb,
                ["-s", status.serial, "pull", remote_tmp, pull_dest],
                timeout=60,
            )
            t_pull_end = time.perf_counter()

            try:
                if os.path.exists(pull_dest):
                    os.remove(pull_dest)
            except OSError:
                pass

            if rc_pull == 0:
                elapsed = max(t_pull_end - t_pull_start, 0.001)
            else:
                elapsed = max(time.perf_counter() - t0, 0.001)

            mb_per_sec = (probe_bytes / (1024 * 1024)) / elapsed
            mbps = (probe_bytes * 8 / 1_000_000) / elapsed
            return SpeedTestResult(
                success=True,
                transport="USB",
                bytes_transferred=probe_bytes,
                elapsed_seconds=round(elapsed, 3),
                megabytes_per_sec=round(mb_per_sec, 2),
                megabits_per_sec=round(mbps, 2),
            )
        finally:
            try:
                if os.path.exists(local_tmp_path):
                    os.remove(local_tmp_path)
            except OSError:
                pass
            if status.serial:
                self._run_adb(adb, ["-s", status.serial, "shell", "rm", "-f", remote_tmp], timeout=10)

    @staticmethod
    def _run_adb(adb_bin: str, args: List[str], timeout: int = 15) -> tuple[int, str]:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                [adb_bin, *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=creationflags,
            )
            return proc.returncode, proc.stdout
        except subprocess.TimeoutExpired:
            return 124, "ADB command timed out."
        except OSError as exc:
            return 127, str(exc)
