# Tessura

**Tessura** is a paired **Android Mobile Downloader + Windows PC Receiver/Verifier/Extractor** designed for downloading multi-part game/archive sets on mobile (`robloxpart01`, `robloxpart1`, `eldenringpart05.rar`, `.zip.001`, `.7z.001`, `.z01`, etc.) and automatically moving or copying the selected parts to a Windows PC for checksum verification and extraction.

Both apps use a clean, modern, flat neutral dark interface (zero glow, zero neon, zero clutter).

---

## Architecture & Repository Layout

```text
tessura/
├── protocol/
│   └── SPEC.md                  # Shared LAN & USB (ADB reverse) HTTP/binary protocol
├── pc/                          # Windows PC Companion (Receive, Verify, Speed-Test, Extract only)
│   ├── tessura_pc/
│   │   ├── archive_parts.py     # Multi-part archive grouping & sequence validation
│   │   ├── extractor.py         # 7-Zip / UnRAR / Python ZIP extraction + per-volume CRC error parser
│   │   ├── usb_bridge.py        # ADB USB detection, USB Debugging prompts, reverse tunnel & USB speed probe
│   │   ├── network_qr.py        # LAN IP discovery + zero-dependency ISO 18004 QR generator
│   │   ├── receiver_server.py   # Resumable binary part receiver, SHA-256 verifier & corrupt-part cleanup
│   │   ├── gui.py               # Flat matte Windows desktop UI + Local Network QR Connect window
│   │   └── main.py              # Desktop & headless entry point
│   ├── tests/
│   │   └── test_pc_companion.py # End-to-end tests (grouping, resume, corrupt part resend, speed test)
│   ├── requirements.txt
│   └── tessura_pc.spec          # PyInstaller spec (when ready to build TessuraPC.exe)
└── android/                     # Native Android App (Kotlin + Jetpack Compose Material 3)
    └── app/src/main/java/com/tessura/mobile/
        ├── engine/              # Parallel HTTP Range downloader, dynamic segment splitting, fast link-refresh resume
        ├── transfer/            # USB & LAN streaming uploader, on-demand speed probes, corrupt-part resend
        └── ui/                  # Clean flat Material 3 screens + CameraX QR scanner
```

---

## Key Capabilities

### 1. Android Segmented Download Engine (`android/`)
- **Multi-Connection Segmented Downloading**: 1–16 concurrent HTTP `Range` connections per file writing into pre-allocated storage, with **dynamic in-flight segment splitting** so idle workers split the largest remaining segment in half.
- **Fast Link-Refresh Resume**: When a temporary/signed link expires (`401`/`403`/`410`) for the exact same file, paste the refreshed URL (`Update Link`) — Tessura verifies `Content-Length` and overlaps 4 KB of boundary bytes already on disk so the download resumes cleanly without restarting.
- **Full Transfer Options**: Speed limiter, exponential-backoff auto-retry, custom `User-Agent`, `Referer`, `Cookie` headers, and post-download `SHA-256` verification.
- **Multi-Part Grouping & Post-Completion PC Automation**:
  - Automatically groups `part01`/`part1` (`.rar`, `.zip`, `.7z`, `.001`, `.z01`, `.r00`).
  - Select any parts -> choose **Cut to PC** or **Copy to PC** + **Automatically Extract on PC** + optional **Archive Password**.
  - **Safe Cut Semantics**: Mobile deletes its local source parts **only** after PC confirms every selected part passed SHA-256 verification and extraction succeeded without CRC errors.

### 2. Windows PC Companion (`pc/`) — Lean Receive, Verify & Extract Only
- Focused strictly on **receiving, verifying, speed-testing, and extracting** (no redundant PC download manager bloat).
- **Two Connection Modes**:
  1. **USB Cable**: Checks ADB status, prompts the user to enable **USB Debugging** if off or unauthorized, sets up `adb reverse tcp:54820 tcp:54820`, and provides an on-demand **Test USB Send Speed** button.
  2. **Local Network (Wi-Fi / LAN)**: Opens a dedicated **Local Network QR Connect** window for instant phone pairing and provides an on-demand **Check Estimated Speed** button (estimated speed is hidden unless explicitly requested).
- **Archive Password on Mobile or PC**: Accepts the archive password from either the Android batch manifest or the PC window input.
- **Corrupt Volume Recovery (`eldenringpart05` Checksum Error)**:
  - Parses WinRAR / UnRAR / 7-Zip / ZIP diagnostics to identify the **exact broken volume** (e.g. `eldenringpart05.rar`).
  - One click (**Delete on PC, Resend Part & Extract Again**) deletes **only** the broken part on PC, resends a fresh verified copy of that part from Android, and automatically re-runs extraction.

---

## Running & Testing Source (No `.exe` or `.apk` Built Yet)

### Run PC Automated Tests
```bash
PYTHONPATH=pc python3 -m unittest discover -s pc/tests -v
```

### Run Windows PC Companion Directly from Source
```bash
PYTHONPATH=pc python3 -m tessura_pc.main
```
*(Optional: install [7-Zip](https://www.7-zip.org/) or WinRAR on Windows, or place `7z.exe` / `UnRAR.exe` and `adb.exe` into `pc/tools/` for `.rar` & `.7z` extraction and USB tunnel support.)*

### Build Commands (For Later When Ready)
- **Windows `.exe`**: `cd pc && pyinstaller tessura_pc.spec`
- **Android `.apk`**: Open `android/` in Android Studio or run `./gradlew assembleDebug`
