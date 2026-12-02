"""Multi-part archive verification, password-aware extraction, and per-volume corruption parser.

Supports:
  1. 7-Zip CLI (`7z` / `7za` / `C:\\Program Files\\7-Zip\\7z.exe`) — handles multi-part `.rar`, `.zip`, `.7z`, `.001`, `.z01`
  2. WinRAR / UnRAR CLI (`unrar` / `UnRAR.exe` / `WinRAR.exe`) — handles RAR4/RAR5 multi-volume archives with detailed volume CRC reporting
  3. Python built-in `zipfile` fallback — handles standard `.zip` and concatenated `.zip.001` volumes when external extractors aren't installed yet

Crucially parses real WinRAR / UnRAR / 7-Zip diagnostic lines to pinpoint the exact broken volume
(e.g., `eldenringpart05.rar` or `robloxpart02.zip`) so Tessura can delete ONLY that broken volume on PC,
request a fresh copy from Android, and automatically re-run extraction.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from .archive_parts import ArchiveGroup, group_archive_files, resolve_first_volume_path


@dataclass
class ExtractionOutcome:
    success: bool
    status: str  # "EXTRACTED" | "CORRUPT_PARTS" | "PASSWORD_REQUIRED" | "WRONG_PASSWORD" | "MISSING_PARTS" | "EXTRACTOR_MISSING" | "ERROR"
    extracted_dir: Optional[Path] = None
    corrupt_parts: List[str] = field(default_factory=list)
    missing_part_numbers: List[int] = field(default_factory=list)
    error_detail: str = ""
    raw_output: str = ""


# Diagnostic regexes covering WinRAR, UnRAR, and 7-Zip outputs:
_RE_PASSWORD_ERRORS = [
    re.compile(r"Wrong password", re.IGNORECASE),
    re.compile(r"Checksum error in the encrypted file.*?\(wrong password\s*\?\)", re.IGNORECASE),
    re.compile(r"Enter password", re.IGNORECASE),
    re.compile(r"Cannot open encrypted archive\. Wrong password", re.IGNORECASE),
    re.compile(r"Data error in encrypted file.*?Wrong password", re.IGNORECASE),
    re.compile(r"encrypted.*?password required", re.IGNORECASE),
]

# Lines that indicate CRC / Checksum / Data corruption in a specific volume:
_RE_VOLUME_CORRUPT_PATTERNS = [
    # WinRAR / UnRAR: "!   C:\...\eldenringpart05.rar: Checksum error in ...\file.bin. The file is corrupt"
    re.compile(r"([^\s\"'\\/]+\.(?:rar|zip|7z|r\d{2,4}|z\d{2,4}|\d{3,5}))\s*:\s*(?:Checksum error|CRC failed|Packed data CRC|Corrupt header|Unexpected end of archive|Read error)", re.IGNORECASE),
    # UnRAR: "CRC failed in ...\data.pak (volume eldenringpart05.rar)" or "in volume eldenringpart05.rar"
    re.compile(r"(?:volume|file)\s+[\"']?(?:.*[\\/])?([^\s\"'\\/]+\.(?:rar|zip|7z|r\d{2,4}|z\d{2,4}|\d{3,5}))[\"']?", re.IGNORECASE),
    # 7-Zip: "ERROR: Data Error : ... eldenringpart05.rar" or "Unavailable data : eldenringpart05.rar"
    re.compile(r"(?:ERROR|CRC Failed|Data Error|Headers Error|Unavailable data|Unexpected end of data)[^\r\n]*?(?:[\\/]|[\s:])([^\s\"'\\/]+\.(?:rar|zip|7z|r\d{2,4}|z\d{2,4}|\d{3,5}))", re.IGNORECASE),
]


def discover_extractors(extra_tools_dir: Optional[Path] = None) -> dict[str, str]:
    """Locate available CLI extractors on Windows / Linux."""
    found: dict[str, str] = {}

    seven_zip_candidates: List[str] = []
    if extra_tools_dir:
        seven_zip_candidates.extend([
            str(extra_tools_dir / "7z.exe"),
            str(extra_tools_dir / "7z"),
            str(extra_tools_dir / "7za.exe"),
        ])
    for cmd in ("7z", "7za", "7zz"):
        resolved = shutil.which(cmd)
        if resolved:
            seven_zip_candidates.append(resolved)
    if os.name == "nt":
        for p in (
            r"C:\Program Files\7-Zip\7z.exe",
            r"C:\Program Files (x86)\7-Zip\7z.exe",
        ):
            if os.path.isfile(p):
                seven_zip_candidates.append(p)
    for c in seven_zip_candidates:
        if os.path.isfile(c):
            found["7z"] = c
            break

    unrar_candidates: List[str] = []
    if extra_tools_dir:
        unrar_candidates.extend([
            str(extra_tools_dir / "UnRAR.exe"),
            str(extra_tools_dir / "unrar"),
        ])
    for cmd in ("unrar", "UnRAR"):
        resolved = shutil.which(cmd)
        if resolved:
            unrar_candidates.append(resolved)
    if os.name == "nt":
        for p in (
            r"C:\Program Files\WinRAR\UnRAR.exe",
            r"C:\Program Files (x86)\WinRAR\UnRAR.exe",
        ):
            if os.path.isfile(p):
                unrar_candidates.append(p)
    for c in unrar_candidates:
        if os.path.isfile(c):
            found["unrar"] = c
            break

    found["zipfile"] = "builtin"
    return found


def parse_corrupt_volumes_from_output(
    output: str,
    known_part_filenames: Iterable[str],
) -> List[str]:
    """Extract exact broken part filenames from WinRAR, UnRAR, or 7-Zip output.

    Matches both structured error lines and direct mentions of known batch part names
    adjacent to CRC / Checksum / Corrupt / Unexpected-end diagnostics.
    """
    known_map = {os.path.basename(fn).lower(): os.path.basename(fn) for fn in known_part_filenames}
    corrupt: List[str] = []

    def _add(candidate: str) -> None:
        base = os.path.basename(candidate.strip(" :.,;()[]\"'")).lower()
        canonical = known_map.get(base)
        if canonical and canonical not in corrupt:
            corrupt.append(canonical)

    # Pass 1: explicit regex patterns
    for pat in _RE_VOLUME_CORRUPT_PATTERNS:
        for m in pat.finditer(output):
            _add(m.group(1))

    # Pass 2: scan line-by-line for error keywords paired with any known volume name
    # Also track "Extracting from <volume>" stateful blocks (standard UnRAR/WinRAR format!)
    # Example UnRAR output:
    #   Extracting from eldenringpart04.rar
    #   ...
    #   Extracting from eldenringpart05.rar
    #   !   Checksum error in eldenring\game.bin. The file is corrupt
    current_volume: Optional[str] = None
    re_extracting_from = re.compile(
        r"(?:Extracting from|Testing archive)\s+(?:.*[\\/])?([^\s\r\n]+)",
        re.IGNORECASE,
    )
    error_keywords = (
        "checksum error",
        "crc failed",
        "data error",
        "corrupt",
        "unexpected end",
        "packed data crc",
        "unavailable data",
        "headers error",
        "bad archive",
        "read error",
    )

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        m_ext = re_extracting_from.search(line)
        if m_ext:
            cand = os.path.basename(m_ext.group(1).strip("\"'"))
            if cand.lower() in known_map:
                current_volume = known_map[cand.lower()]

        lower_line = line.lower()
        if any(k in lower_line for k in error_keywords):
            matched_on_line = False
            for lower_known, canonical in known_map.items():
                if lower_known in lower_line:
                    _add(canonical)
                    matched_on_line = True
            if not matched_on_line and current_volume:
                _add(current_volume)

    return corrupt


def is_password_error(output: str) -> bool:
    return any(p.search(output) is not None for p in _RE_PASSWORD_ERRORS)


class ArchiveExtractor:
    """Orchestrates multi-part archive integrity verification & extraction."""

    def __init__(self, extra_tools_dir: Optional[Path] = None) -> None:
        self.extra_tools_dir = extra_tools_dir
        self._proc_lock = threading.Lock()
        self._active_proc: Optional[subprocess.Popen[str]] = None
        self._cancel_requested = False

    def cancel_active_extraction(self) -> bool:
        """Immediately terminate any active 7-Zip / UnRAR child process."""
        self._cancel_requested = True
        with self._proc_lock:
            proc = self._active_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            return True
        return False

    def available_extractors(self) -> dict[str, str]:
        return discover_extractors(self.extra_tools_dir)

    def extract_batch(
        self,
        staging_dir: Path,
        output_dir: Path,
        part_filenames: List[str],
        password: Optional[str] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> ExtractionOutcome:
        """Verify and extract a multi-part or single archive from `staging_dir` into `output_dir`."""
        self._cancel_requested = False
        if not part_filenames:
            return ExtractionOutcome(
                success=False,
                status="ERROR",
                error_detail="No archive parts specified for extraction.",
            )

        # Ensure all listed parts actually exist on disk
        missing_files = [fn for fn in part_filenames if not (staging_dir / fn).is_file()]
        if missing_files:
            return ExtractionOutcome(
                success=False,
                status="CORRUPT_PARTS",
                corrupt_parts=missing_files,
                error_detail=f"Missing part files on PC: {', '.join(missing_files)}",
            )

        groups: List[ArchiveGroup] = group_archive_files(part_filenames)
        fmt = groups[0].archive_format if groups else "zip"

        # Enforce contiguous sequence only for linked multi-volume formats (.rar, .7z, .zip.001, .z01).
        # Independent `.zip` part subsets (e.g. user explicitly selected `robloxpart01.zip` and `robloxpart05.zip`)
        # can each be extracted independently unless they are `.zip.001` or `.z01` spanned streams.
        requires_contiguous_volumes = fmt in ("rar", "7z", "split") or any(
            re.search(r"(?:\.zip\.\d{2,5}|\.z\d{2,4})$", fn, re.IGNORECASE) is not None
            for fn in part_filenames
        )
        if groups and requires_contiguous_volumes:
            missing_nums = groups[0].missing_part_numbers()
            if missing_nums:
                return ExtractionOutcome(
                    success=False,
                    status="MISSING_PARTS",
                    missing_part_numbers=missing_nums,
                    error_detail=f"Archive sequence is missing volume number(s): {missing_nums}",
                )

        first_vol = resolve_first_volume_path(staging_dir, part_filenames)
        if first_vol is None:
            return ExtractionOutcome(
                success=False,
                status="ERROR",
                error_detail="Could not identify entry volume among parts.",
            )

        output_dir.mkdir(parents=True, exist_ok=True)
        tools = self.available_extractors()

        # Prefer UnRAR for `.rar` when available (gives exact per-volume "Extracting from partXX.rar" logs!)
        if fmt == "rar" and "unrar" in tools:
            return self._run_unrar(
                unrar_bin=tools["unrar"],
                first_vol=first_vol,
                output_dir=output_dir,
                part_filenames=part_filenames,
                password=password,
                on_log=on_log,
            )

        # Distinguish linked multi-volume ZIPs (`.zip.001` or `.z01`..`.zip`) from independent `.zip` files
        # (`robloxpart01.zip`, `robloxpart02.zip` where each file is its own standalone `.zip` archive!).
        is_linked_split_zip = fmt == "zip" and any(
            re.search(r"(?:\.zip\.\d{2,5}|\.z\d{2,4})$", fn, re.IGNORECASE) is not None
            for fn in part_filenames
        )
        is_multiple_standalone_zips = fmt == "zip" and len(part_filenames) > 1 and not is_linked_split_zip

        # Next prefer 7-Zip for linked multi-part formats (.rar, .7z, .001, .z01) and single archives,
        # OR iterate per-file with 7-Zip when extracting multiple standalone `.zip` part files!
        if "7z" in tools:
            if is_multiple_standalone_zips:
                ordered_names = groups[0].ordered_filenames if groups else list(part_filenames)
                corrupt_zips: List[str] = []
                details: List[str] = []
                raw_chunks: List[str] = []
                for name in ordered_names:
                    sub = self._run_7zip(
                        seven_zip_bin=tools["7z"],
                        first_vol=staging_dir / name,
                        output_dir=output_dir,
                        part_filenames=[name],
                        password=password,
                        on_log=on_log,
                    )
                    raw_chunks.append(sub.raw_output)
                    if not sub.success:
                        if sub.status in ("PASSWORD_REQUIRED", "WRONG_PASSWORD"):
                            return sub
                        corrupt_zips.append(name)
                        details.append(f"{name}: {sub.error_detail}")
                if corrupt_zips:
                    return ExtractionOutcome(
                        success=False,
                        status="CORRUPT_PARTS",
                        corrupt_parts=corrupt_zips,
                        error_detail="; ".join(details),
                        raw_output="\n".join(raw_chunks),
                    )
                return ExtractionOutcome(
                    success=True,
                    status="EXTRACTED",
                    extracted_dir=output_dir,
                    raw_output="\n".join(raw_chunks),
                )

            return self._run_7zip(
                seven_zip_bin=tools["7z"],
                first_vol=first_vol,
                output_dir=output_dir,
                part_filenames=part_filenames,
                password=password,
                on_log=on_log,
            )

        # Built-in Python fallback for `.zip` and `.zip.001`..`.zip.NNN`
        if fmt in ("zip", "split"):
            return self._run_builtin_zip(
                staging_dir=staging_dir,
                first_vol=first_vol,
                output_dir=output_dir,
                part_filenames=part_filenames,
                password=password,
                on_log=on_log,
            )

        return ExtractionOutcome(
            success=False,
            status="EXTRACTOR_MISSING",
            error_detail=(
                f"Archive format '.{fmt}' requires 7-Zip (7z.exe) or WinRAR/UnRAR (UnRAR.exe) on PC. "
                "Install 7-Zip or drop 7z.exe into Tessura's tools folder."
            ),
        )

    def _run_unrar(
        self,
        unrar_bin: str,
        first_vol: Path,
        output_dir: Path,
        part_filenames: List[str],
        password: Optional[str],
        on_log: Optional[Callable[[str], None]],
    ) -> ExtractionOutcome:
        pw_flag = f"-p{password}" if password else "-p-"
        cmd = [
            unrar_bin,
            "x",
            "-o+",
            "-y",
            pw_flag,
            str(first_vol),
            str(output_dir) + os.sep,
        ]
        code, combined = self._exec_stream(cmd, on_log)
        if code == 0:
            return ExtractionOutcome(
                success=True,
                status="EXTRACTED",
                extracted_dir=output_dir,
                raw_output=combined,
            )

        if is_password_error(combined):
            status = "WRONG_PASSWORD" if password else "PASSWORD_REQUIRED"
            return ExtractionOutcome(
                success=False,
                status=status,
                error_detail="Password required or incorrect password for encrypted RAR archive.",
                raw_output=combined,
            )

        corrupt = parse_corrupt_volumes_from_output(combined, part_filenames)
        if corrupt:
            return ExtractionOutcome(
                success=False,
                status="CORRUPT_PARTS",
                corrupt_parts=corrupt,
                error_detail=f"Checksum/CRC error in volume(s): {', '.join(corrupt)}",
                raw_output=combined,
            )

        return ExtractionOutcome(
            success=False,
            status="ERROR",
            error_detail=self._summarize_error(combined, code),
            raw_output=combined,
        )

    def _run_7zip(
        self,
        seven_zip_bin: str,
        first_vol: Path,
        output_dir: Path,
        part_filenames: List[str],
        password: Optional[str],
        on_log: Optional[Callable[[str], None]],
    ) -> ExtractionOutcome:
        pw_arg = f"-p{password}" if password else "-p-"
        cmd = [
            seven_zip_bin,
            "x",
            "-y",
            "-bb1",
            pw_arg,
            f"-o{output_dir}",
            str(first_vol),
        ]
        code, combined = self._exec_stream(cmd, on_log)
        if code == 0:
            return ExtractionOutcome(
                success=True,
                status="EXTRACTED",
                extracted_dir=output_dir,
                raw_output=combined,
            )

        if is_password_error(combined):
            status = "WRONG_PASSWORD" if password else "PASSWORD_REQUIRED"
            return ExtractionOutcome(
                success=False,
                status=status,
                error_detail="Password required or incorrect password for archive.",
                raw_output=combined,
            )

        corrupt = parse_corrupt_volumes_from_output(combined, part_filenames)
        if not corrupt and len(part_filenames) == 1 and code == 2:
            corrupt = [os.path.basename(part_filenames[0])]
        if corrupt:
            return ExtractionOutcome(
                success=False,
                status="CORRUPT_PARTS",
                corrupt_parts=corrupt,
                error_detail=f"Checksum/CRC error in volume(s): {', '.join(corrupt)}",
                raw_output=combined,
            )

        return ExtractionOutcome(
            success=False,
            status="ERROR",
            error_detail=self._summarize_error(combined, code),
            raw_output=combined,
        )

    def _run_builtin_zip(
        self,
        staging_dir: Path,
        first_vol: Path,
        output_dir: Path,
        part_filenames: List[str],
        password: Optional[str],
        on_log: Optional[Callable[[str], None]],
    ) -> ExtractionOutcome:
        """Pure-Python extractor supporting single `.zip`, split `.zip.001`..`.zip.NNN`,
        and independent multi-part `.zip` archives (`robloxpart01.zip`, `robloxpart02.zip`),
        with exact per-part byte-range mapping so corrupt chunks map back to the exact broken part!
        """
        groups = group_archive_files(part_filenames)
        ordered_names = groups[0].ordered_filenames if groups else list(part_filenames)
        ordered_paths = [staging_dir / fn for fn in ordered_names]

        # Case A: `.zip.001`, `.zip.002`, ... concatenated byte stream of a single logical ZIP
        is_concat_split = all(
            re.search(r"\.zip\.\d{2,5}$", fn, re.IGNORECASE) is not None
            for fn in ordered_names
        )

        if is_concat_split and len(ordered_paths) > 1:
            return self._extract_concat_split_zip(
                ordered_paths=ordered_paths,
                output_dir=output_dir,
                password=password,
                on_log=on_log,
            )

        # Case B: Each part is an individual `.zip` (`robloxpart01.zip`, `robloxpart02.zip`) or single `.zip`
        corrupt_parts: List[str] = []
        error_messages: List[str] = []
        pwd_bytes = password.encode("utf-8") if password else None

        for p in ordered_paths:
            if on_log:
                on_log(f"Verifying and extracting {p.name}...")
            try:
                with zipfile.ZipFile(p, "r") as zf:
                    # Check if encrypted and password missing
                    encrypted_infos = [info for info in zf.infolist() if info.flag_bits & 0x1]
                    if encrypted_infos and not pwd_bytes:
                        return ExtractionOutcome(
                            success=False,
                            status="PASSWORD_REQUIRED",
                            error_detail=f"Archive {p.name} is password-protected.",
                        )
                    bad_member = zf.testzip() if not encrypted_infos else None
                    if bad_member is not None:
                        corrupt_parts.append(p.name)
                        error_messages.append(f"{p.name}: CRC checksum error in '{bad_member}'")
                        continue
                    zf.extractall(path=output_dir, pwd=pwd_bytes)
            except RuntimeError as exc:
                msg = str(exc)
                if "password" in msg.lower() or "bad password" in msg.lower():
                    status = "WRONG_PASSWORD" if password else "PASSWORD_REQUIRED"
                    return ExtractionOutcome(
                        success=False,
                        status=status,
                        error_detail=f"{p.name}: {msg}",
                    )
                corrupt_parts.append(p.name)
                error_messages.append(f"{p.name}: {msg}")
            except (zipfile.BadZipFile, zlib_error_types(), EOFError, OSError) as exc:
                corrupt_parts.append(p.name)
                error_messages.append(f"{p.name}: {exc}")

        if corrupt_parts:
            return ExtractionOutcome(
                success=False,
                status="CORRUPT_PARTS",
                corrupt_parts=corrupt_parts,
                error_detail="; ".join(error_messages),
            )

        return ExtractionOutcome(
            success=True,
            status="EXTRACTED",
            extracted_dir=output_dir,
        )

    def _extract_concat_split_zip(
        self,
        ordered_paths: List[Path],
        output_dir: Path,
        password: Optional[str],
        on_log: Optional[Callable[[str], None]],
    ) -> ExtractionOutcome:
        """Virtual multi-volume reader for `.zip.001` + `.zip.002` + ... without doubling disk usage,
        tracking byte spans per volume so any CRC error pinpoints the exact `.zip.00X` volume!
        """
        spans: List[tuple[int, int, Path]] = []
        cursor = 0
        for p in ordered_paths:
            sz = p.stat().st_size
            spans.append((cursor, cursor + sz, p))
            cursor += sz

        def volumes_overlapping(start_byte: int, end_byte: int) -> List[str]:
            hit: List[str] = []
            for s, e, p in spans:
                if max(s, start_byte) < min(e, max(start_byte + 1, end_byte)):
                    hit.append(p.name)
            return hit

        pwd_bytes = password.encode("utf-8") if password else None
        corrupt_parts: List[str] = []
        errors: List[str] = []

        with _MultiVolumeStream(spans) as stream:
            try:
                with zipfile.ZipFile(stream, "r") as zf:
                    infos = zf.infolist()
                    if any(i.flag_bits & 0x1 for i in infos) and not pwd_bytes:
                        return ExtractionOutcome(
                            success=False,
                            status="PASSWORD_REQUIRED",
                            error_detail="Split ZIP archive requires a password.",
                        )
                    for info in infos:
                        if on_log:
                            on_log(f"Extracting {info.filename}...")
                        start_b = info.header_offset
                        end_b = start_b + max(info.compress_size, 1) + 128
                        try:
                            zf.extract(info, path=output_dir, pwd=pwd_bytes)
                        except RuntimeError as exc:
                            msg = str(exc)
                            if "password" in msg.lower():
                                return ExtractionOutcome(
                                    success=False,
                                    status="WRONG_PASSWORD" if password else "PASSWORD_REQUIRED",
                                    error_detail=msg,
                                )
                            for v in volumes_overlapping(start_b, end_b):
                                if v not in corrupt_parts:
                                    corrupt_parts.append(v)
                            errors.append(f"{info.filename}: {msg}")
                        except Exception as exc:
                            for v in volumes_overlapping(start_b, end_b):
                                if v not in corrupt_parts:
                                    corrupt_parts.append(v)
                            errors.append(f"{info.filename}: {exc}")
            except zipfile.BadZipFile as exc:
                # Central directory lives at the end of a ZIP, i.e., the final volume
                last_vol = ordered_paths[-1].name
                return ExtractionOutcome(
                    success=False,
                    status="CORRUPT_PARTS",
                    corrupt_parts=[last_vol],
                    error_detail=f"Corrupt central directory in {last_vol}: {exc}",
                )

        if corrupt_parts:
            return ExtractionOutcome(
                success=False,
                status="CORRUPT_PARTS",
                corrupt_parts=corrupt_parts,
                error_detail="; ".join(errors),
            )

        return ExtractionOutcome(
            success=True,
            status="EXTRACTED",
            extracted_dir=output_dir,
        )

    def _exec_stream(self, cmd: List[str], on_log: Optional[Callable[[str], None]]) -> tuple[int, str]:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        with self._proc_lock:
            self._active_proc = proc
        lines: List[str] = []
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.append(line)
                if on_log:
                    on_log(line.rstrip("\r\n"))
            code = proc.wait()
        finally:
            with self._proc_lock:
                if self._active_proc is proc:
                    self._active_proc = None
        if self._cancel_requested:
            return 255, "Extraction stopped by user."
        return code, "".join(lines)

    @staticmethod
    def _summarize_error(output: str, code: int) -> str:
        tail = [ln.strip() for ln in output.splitlines() if ln.strip()][-4:]
        if tail:
            return f"Extractor exited with code {code}: " + " | ".join(tail)
        return f"Extractor exited with code {code}"


def zlib_error_types() -> tuple[type[BaseException], ...]:
    import zlib
    return (zlib.error,)


class _MultiVolumeStream:
    """Seekable read-only file-like view across multiple split archive files on disk."""

    def __init__(self, spans: List[tuple[int, int, Path]]) -> None:
        self._spans = spans
        self._total = spans[-1][1] if spans else 0
        self._pos = 0
        self._handles: dict[Path, object] = {}

    def __enter__(self) -> "_MultiVolumeStream":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        for h in self._handles.values():
            try:
                h.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        self._handles.clear()

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_SET:
            self._pos = max(0, offset)
        elif whence == os.SEEK_CUR:
            self._pos = max(0, self._pos + offset)
        elif whence == os.SEEK_END:
            self._pos = max(0, self._total + offset)
        return self._pos

    def read(self, size: int = -1) -> bytes:
        if self._pos >= self._total:
            return b""
        remaining = (self._total - self._pos) if (size is None or size < 0) else min(size, self._total - self._pos)
        chunks: List[bytes] = []
        while remaining > 0 and self._pos < self._total:
            for start, end, path in self._spans:
                if start <= self._pos < end:
                    fh = self._handles.get(path)
                    if fh is None:
                        fh = open(path, "rb")
                        self._handles[path] = fh
                    fh.seek(self._pos - start)  # type: ignore[attr-defined]
                    to_read = min(remaining, end - self._pos)
                    data = fh.read(to_read)  # type: ignore[attr-defined]
                    if not data:
                        return b"".join(chunks)
                    chunks.append(data)
                    self._pos += len(data)
                    remaining -= len(data)
                    break
            else:
                break
        return b"".join(chunks)
