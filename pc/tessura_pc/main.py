"""Entry point for Tessura PC Companion (GUI or headless receiver CLI).

Supports both direct Python package execution (`python -m tessura_pc.main`) and
standalone PyInstaller frozen execution (`TessuraPC.exe`).
"""

from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    # Frozen PyInstaller top-level script or direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tessura_pc.network_qr import build_pairing_info
    from tessura_pc.receiver_server import ReceiverServer, ReceiverState
else:
    from .network_qr import build_pairing_info
    from .receiver_server import ReceiverServer, ReceiverState


def resolve_tools_dir() -> Path:
    """Resolve bundled or adjacent `tools/` directory (for `adb.exe`, `7z.exe`, `UnRAR.exe`)."""
    if getattr(sys, "frozen", False):
        exe_dir_tools = Path(sys.executable).resolve().parent / "tools"
        if exe_dir_tools.is_dir():
            return exe_dir_tools
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundled = Path(meipass) / "tools"
            if bundled.is_dir():
                return bundled
        return exe_dir_tools
    return Path(__file__).resolve().parent.parent / "tools"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tessura-pc",
        description="Tessura Windows PC Companion — Receive, Verify & Extract Multi-Part Archives",
    )
    parser.add_argument("--port", type=int, default=54820, help="TCP port for LAN & USB ADB tunnel (default: 54820)")
    parser.add_argument("--staging-dir", type=Path, default=Path.home() / "Downloads" / "Tessura" / "Staging")
    parser.add_argument("--extract-dir", type=Path, default=Path.home() / "Downloads" / "Tessura" / "Extracted")
    parser.add_argument("--headless", action="store_true", help="Run receiver server without opening desktop GUI")
    args = parser.parse_args(argv)

    if args.headless:
        pairing = build_pairing_info(port=args.port)
        tools_dir = resolve_tools_dir()
        state = ReceiverState(
            staging_root=args.staging_dir,
            extract_root=args.extract_dir,
            pairing_token=pairing.token,
            tools_dir=tools_dir,
            on_event=lambda etype, payload: print(f"[{etype}] {payload}", flush=True),
        )
        server = ReceiverServer(state, host="0.0.0.0", port=args.port)
        bound = server.start()
        print(f"Tessura PC Receiver listening on {pairing.host}:{bound}")
        print(f"Pairing QR JSON: {pairing.to_json()}")
        stop = False

        def _sig_handler(signum, frame) -> None:
            nonlocal stop
            stop = True

        signal.signal(signal.SIGINT, _sig_handler)
        signal.signal(signal.SIGTERM, _sig_handler)
        try:
            while not stop:
                time.sleep(0.5)
        finally:
            server.stop()
        return 0

    if __package__ in (None, ""):
        from tessura_pc.gui import TessuraPcApp
    else:
        from .gui import TessuraPcApp

    app = TessuraPcApp(
        staging_root=args.staging_dir,
        extract_root=args.extract_dir,
        port=args.port,
    )
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
