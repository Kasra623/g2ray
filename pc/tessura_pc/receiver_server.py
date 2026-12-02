"""PC Receiver Server — Lean, zero-bloat HTTP/binary receiver for Tessura.

Focused strictly on what the PC side needs:
  1. Receive multi-part archive streams over LAN or USB (`adb reverse`) with byte-offset resume
  2. Compute & verify SHA-256 per volume on arrival
  3. On-demand LAN speed test endpoint (`/api/v1/speedtest/upload` & `/api/v1/speedtest/download`)
  4. Password-aware extraction (accepting password from either Mobile batch manifest or PC UI)
  5. Per-volume corruption detection (`eldenringpart05.rar` checksum error -> delete broken file on PC,
     mark ONLY that volume for re-send from Mobile, then re-extract cleanly)
  6. Safe `CUT` semantics: signals `can_delete_mobile_source = True` ONLY after all selected parts
     are verified (and extracted cleanly if `auto_extract` is enabled).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

from .extractor import ArchiveExtractor, ExtractionOutcome


@dataclass
class PartRecord:
    part_name: str
    part_index: int
    size_bytes: int
    expected_sha256: Optional[str] = None
    received_bytes: int = 0
    actual_sha256: Optional[str] = None
    status: str = "PENDING"  # "PENDING" | "RECEIVING" | "VERIFIED" | "CORRUPT"
    error_detail: str = ""
    resend_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "part_name": self.part_name,
            "part_index": self.part_index,
            "size_bytes": self.size_bytes,
            "expected_sha256": self.expected_sha256,
            "received_bytes": self.received_bytes,
            "actual_sha256": self.actual_sha256,
            "status": self.status,
            "error_detail": self.error_detail,
            "resend_count": self.resend_count,
        }


@dataclass
class BatchSession:
    batch_id: str
    group_name: str
    transfer_action: str  # "COPY" | "CUT"
    auto_extract: bool
    delete_parts_on_pc_after_extract: bool
    archive_password: Optional[str]
    transport: str  # "LAN" | "USB"
    staging_dir: Path
    extract_dir: Path
    parts: Dict[str, PartRecord] = field(default_factory=dict)
    status: str = "RECEIVING"
    # Status values:
    # "RECEIVING" | "READY_TO_EXTRACT" | "EXTRACTING" | "EXTRACTED" |
    # "COMPLETED" | "CORRUPT_PARTS" | "PASSWORD_REQUIRED" | "WRONG_PASSWORD" | "ERROR"
    corrupt_parts: List[str] = field(default_factory=list)
    error_detail: str = ""
    created_at: float = field(default_factory=time.time)
    lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def can_delete_mobile_source(self) -> bool:
        """For CUT-to-PC mode, mobile must only delete its local source parts when PC confirms safety."""
        with self.lock:
            if not self.parts:
                return False
            all_verified = all(p.status == "VERIFIED" for p in self.parts.values())
            if not all_verified:
                return False
            if self.auto_extract:
                return self.status == "EXTRACTED"
            return self.status in ("COMPLETED", "EXTRACTED")

    def ordered_part_names(self) -> List[str]:
        with self.lock:
            return [
                p.part_name
                for p in sorted(self.parts.values(), key=lambda item: (item.part_index, item.part_name.lower()))
            ]

    def to_dict(self) -> Dict[str, Any]:
        with self.lock:
            ordered = sorted(self.parts.values(), key=lambda item: (item.part_index, item.part_name.lower()))
            total_bytes = sum(p.size_bytes for p in ordered)
            received_bytes = sum(p.received_bytes for p in ordered)
            return {
                "batch_id": self.batch_id,
                "group_name": self.group_name,
                "transfer_action": self.transfer_action,
                "auto_extract": self.auto_extract,
                "delete_parts_on_pc_after_extract": self.delete_parts_on_pc_after_extract,
                "has_password": bool(self.archive_password),
                "transport": self.transport,
                "status": self.status,
                "corrupt_parts": list(self.corrupt_parts),
                "error_detail": self.error_detail,
                "staging_dir": str(self.staging_dir),
                "extract_dir": str(self.extract_dir),
                "total_bytes": total_bytes,
                "received_bytes": received_bytes,
                "can_delete_mobile_source": self.can_delete_mobile_source,
                "parts": [p.to_dict() for p in ordered],
            }


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class ReceiverState:
    def __init__(
        self,
        staging_root: Path,
        extract_root: Path,
        pairing_token: str,
        tools_dir: Optional[Path] = None,
        on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> None:
        self.staging_root = staging_root
        self.extract_root = extract_root
        self.pairing_token = pairing_token
        self.extractor = ArchiveExtractor(extra_tools_dir=tools_dir)
        self.on_event = on_event
        self.batches: Dict[str, BatchSession] = {}
        self.lock = threading.RLock()
        self.last_lan_speed_mb_s: Optional[float] = None

        self.staging_root.mkdir(parents=True, exist_ok=True)
        self.extract_root.mkdir(parents=True, exist_ok=True)

    def emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.on_event:
            try:
                self.on_event(event_type, payload)
            except Exception:
                pass

    def set_pc_password_override(self, batch_id: str, password: str) -> Optional[BatchSession]:
        with self.lock:
            batch = self.batches.get(batch_id)
        if not batch:
            return None
        with batch.lock:
            batch.archive_password = password
        self.emit("password_updated", {"batch_id": batch_id})
        return batch

    def delete_corrupt_part_on_pc(self, batch_id: str, part_name: str) -> bool:
        """Delete broken volume on PC so Mobile can re-send a clean copy."""
        safe_name = os.path.basename(part_name)
        with self.lock:
            batch = self.batches.get(batch_id)
        if not batch:
            return False

        with batch.lock:
            rec = batch.parts.get(safe_name)
            if not rec:
                return False
            target = batch.staging_dir / safe_name
            if target.exists():
                try:
                    target.unlink()
                except OSError:
                    return False
            rec.received_bytes = 0
            rec.actual_sha256 = None
            rec.status = "PENDING"
            rec.error_detail = "Deleted broken volume on PC; awaiting clean resend from mobile."
            rec.resend_count += 1
            if safe_name in batch.corrupt_parts:
                batch.corrupt_parts.remove(safe_name)
            batch.status = "RECEIVING"

        self.emit(
            "part_deleted_for_resend",
            {"batch_id": batch_id, "part_name": safe_name},
        )
        return True

    def stop_active_batch(self, batch_id: Optional[str] = None) -> bool:
        """Stop active extraction or incoming receive state for a batch."""
        stopped_proc = self.extractor.cancel_active_extraction()
        with self.lock:
            targets = [self.batches[batch_id]] if (batch_id and batch_id in self.batches) else list(self.batches.values())
        for b in targets:
            with b.lock:
                if b.status in ("RECEIVING", "READY_TO_EXTRACT", "EXTRACTING"):
                    b.status = "STOPPED"
                    b.error_detail = "Stopped by user on PC."
                    for p in b.parts.values():
                        if p.status == "RECEIVING":
                            p.status = "STOPPED"
        self.emit("batch_stopped", {"batch_id": batch_id, "stopped_extractor": stopped_proc})
        return True

    def remove_or_delete_part(
        self,
        batch_id: str,
        part_name: str,
        delete_file_on_disk: bool,
    ) -> bool:
        """Remove a part entry from the PC table, optionally deleting its staged file on PC disk."""
        safe_name = os.path.basename(part_name)
        with self.lock:
            batch = self.batches.get(batch_id)
            if not batch:
                return False
            with batch.lock:
                rec = batch.parts.pop(safe_name, None)
                if rec is None:
                    return False
                if safe_name in batch.corrupt_parts:
                    batch.corrupt_parts.remove(safe_name)
                target = batch.staging_dir / safe_name
                if delete_file_on_disk and target.exists():
                    try:
                        target.unlink()
                    except OSError:
                        pass
                empty_now = len(batch.parts) == 0
            if empty_now:
                self.batches.pop(batch_id, None)
                if delete_file_on_disk and batch.staging_dir.exists():
                    try:
                        batch.staging_dir.rmdir()
                    except OSError:
                        pass
        self.emit("part_removed", {"batch_id": batch_id, "part_name": safe_name, "deleted_file": delete_file_on_disk})
        return True

    def clear_all_batches(self, delete_files_on_disk: bool) -> int:
        self.extractor.cancel_active_extraction()
        with self.lock:
            all_batches = list(self.batches.values())
            self.batches.clear()
        count = 0
        for b in all_batches:
            with b.lock:
                for pname in list(b.parts.keys()):
                    count += 1
                    if delete_files_on_disk:
                        fp = b.staging_dir / pname
                        if fp.exists():
                            try:
                                fp.unlink()
                            except OSError:
                                pass
                if delete_files_on_disk and b.staging_dir.exists():
                    try:
                        b.staging_dir.rmdir()
                    except OSError:
                        pass
        self.emit("batches_cleared", {"count": count, "deleted_files": delete_files_on_disk})
        return count

    def run_extraction(
        self,
        batch_id: str,
        password_override: Optional[str] = None,
    ) -> ExtractionOutcome:
        with self.lock:
            batch = self.batches.get(batch_id)
        if not batch:
            return ExtractionOutcome(
                success=False,
                status="ERROR",
                error_detail=f"Unknown batch_id '{batch_id}'.",
            )

        with batch.lock:
            if password_override is not None and password_override != "":
                batch.archive_password = password_override
            pwd = batch.archive_password
            part_names = batch.ordered_part_names()
            staging_dir = batch.staging_dir
            extract_dir = batch.extract_dir
            batch.status = "EXTRACTING"
            batch.error_detail = ""
            batch.corrupt_parts = []

        self.emit("extraction_started", {"batch_id": batch_id, "group_name": batch.group_name})

        outcome = self.extractor.extract_batch(
            staging_dir=staging_dir,
            output_dir=extract_dir,
            part_filenames=part_names,
            password=pwd,
            on_log=lambda line: self.emit("extraction_log", {"batch_id": batch_id, "line": line}),
        )

        with batch.lock:
            if outcome.success:
                batch.status = "EXTRACTED"
                batch.corrupt_parts = []
                batch.error_detail = ""
                if batch.delete_parts_on_pc_after_extract:
                    for fn in part_names:
                        fp = staging_dir / fn
                        if fp.exists():
                            try:
                                fp.unlink()
                            except OSError:
                                pass
            else:
                batch.status = outcome.status
                batch.corrupt_parts = list(outcome.corrupt_parts)
                batch.error_detail = outcome.error_detail
                for bad_fn in outcome.corrupt_parts:
                    if bad_fn in batch.parts:
                        batch.parts[bad_fn].status = "CORRUPT"
                        batch.parts[bad_fn].error_detail = outcome.error_detail

        self.emit("extraction_finished", batch.to_dict())
        return outcome


class _TessuraHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], state: ReceiverState) -> None:
        super().__init__(server_address, _TessuraRequestHandler)
        self.state = state


class _TessuraRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> ReceiverState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console silent and clean; structured events go to ReceiverState.on_event
        return

    def _check_auth(self) -> bool:
        expected = self.state.pairing_token
        if not expected:
            return True
        # Loopback connections (`127.0.0.1` / `::1`) arrive via local USB `adb reverse` tunnel
        # (already hardware-authorized via Android USB Debugging) or local PC speed probe.
        client_ip = self.client_address[0]
        if client_ip in ("127.0.0.1", "::1") and not self.headers.get("X-Tessura-Token"):
            return True
        provided = self.headers.get("X-Tessura-Token", "")
        if provided != expected:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "invalid_pairing_token"})
            return False
        return True

    def _send_json(self, status: int | HTTPStatus, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    # ------------------------------------------------------------------
    # HTTP Verbs
    # ------------------------------------------------------------------

    def do_HEAD(self) -> None:
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        parts = [unquote(seg) for seg in parsed.path.strip("/").split("/") if seg]
        # HEAD /api/v1/batches/{batch_id}/parts/{part_name}
        if len(parts) == 6 and parts[:3] == ["api", "v1", "batches"] and parts[4] == "parts":
            batch_id = parts[3]
            part_name = os.path.basename(parts[5])
            with self.state.lock:
                batch = self.state.batches.get(batch_id)
            if not batch:
                self.send_response(HTTPStatus.NOT_FOUND)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            with batch.lock:
                rec = batch.parts.get(part_name)
                target = batch.staging_dir / part_name
                on_disk = target.stat().st_size if target.is_file() else 0
                status = rec.status if rec else "UNKNOWN"
            self.send_response(HTTPStatus.OK)
            self.send_header("X-Received-Bytes", str(on_disk))
            self.send_header("X-Part-Status", status)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return

        self.send_response(HTTPStatus.NOT_FOUND)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self) -> None:
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        segs = [unquote(s) for s in parsed.path.strip("/").split("/") if s]

        # GET /api/v1/status
        if segs == ["api", "v1", "status"]:
            usage = shutil.disk_usage(self.state.staging_root)
            client_ip = self.client_address[0]
            transport_hint = "USB" if client_ip.startswith("127.") else "LAN"
            self.state.emit("client_connected", {"client_ip": client_ip, "transport": transport_hint})
            self._send_json(
                HTTPStatus.OK,
                {
                    "app": "tessura-pc",
                    "version": "1.0.0",
                    "pc_name": socket.gethostname() or "TESSURA-PC",
                    "transport_detected": transport_hint,
                    "free_space_bytes": usage.free,
                    "staging_dir": str(self.state.staging_root),
                    "extract_dir": str(self.state.extract_root),
                    "extractors": list(self.state.extractor.available_extractors().keys()),
                },
            )
            return

        # GET /api/v1/speedtest/download?bytes=16777216 (On-demand LAN speed probe)
        if segs == ["api", "v1", "speedtest", "download"]:
            qs = parse_qs(parsed.query)
            total = int(qs.get("bytes", ["16777216"])[0])
            total = max(65536, min(total, 134_217_728))
            chunk = os.urandom(262_144)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(total))
            self.send_header("Connection", "close")
            self.end_headers()
            sent = 0
            t0 = time.perf_counter()
            while sent < total:
                step = min(len(chunk), total - sent)
                self.wfile.write(chunk[:step])
                sent += step
            elapsed = max(time.perf_counter() - t0, 0.001)
            mb_s = round((total / (1024 * 1024)) / elapsed, 2)
            self.state.last_lan_speed_mb_s = mb_s
            self.state.emit("speedtest_completed", {"direction": "download", "mb_per_sec": mb_s})
            return

        # GET /api/v1/batches
        if segs == ["api", "v1", "batches"]:
            with self.state.lock:
                items = [b.to_dict() for b in self.state.batches.values()]
            self._send_json(HTTPStatus.OK, {"batches": items})
            return

        # GET /api/v1/batches/{batch_id}
        if len(segs) == 4 and segs[:3] == ["api", "v1", "batches"]:
            batch_id = segs[3]
            with self.state.lock:
                batch = self.state.batches.get(batch_id)
            if not batch:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "batch_not_found"})
                return
            self._send_json(HTTPStatus.OK, batch.to_dict())
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        segs = [unquote(s) for s in parsed.path.strip("/").split("/") if s]

        # POST /api/v1/speedtest/upload  (On-demand estimated speed test from Mobile -> PC)
        if segs == ["api", "v1", "speedtest", "upload"]:
            length = int(self.headers.get("Content-Length", "0"))
            t0 = time.perf_counter()
            remaining = length
            while remaining > 0:
                buf = self.rfile.read(min(262_144, remaining))
                if not buf:
                    break
                remaining -= len(buf)
            elapsed = max(time.perf_counter() - t0, 0.0005)
            received = length - remaining
            mb_per_sec = round((received / (1024 * 1024)) / elapsed, 2)
            mbps = round((received * 8 / 1_000_000) / elapsed, 2)
            transport = "USB" if self.client_address[0].startswith("127.") else "LAN"
            self.state.last_lan_speed_mb_s = mb_per_sec
            result = {
                "transport": transport,
                "bytes_received": received,
                "elapsed_ms": round(elapsed * 1000, 1),
                "megabytes_per_sec": mb_per_sec,
                "megabits_per_sec": mbps,
            }
            self.state.emit("speedtest_completed", result)
            self._send_json(HTTPStatus.OK, result)
            return

        # POST /api/v1/batches
        if segs == ["api", "v1", "batches"]:
            data = self._read_json_body()
            batch_id = str(data.get("batch_id") or f"batch-{int(time.time() * 1000)}")
            group_name = os.path.basename(str(data.get("group_name") or "archive")).strip() or "archive"
            transfer_action = str(data.get("transfer_action") or "COPY").upper()
            if transfer_action not in ("COPY", "CUT"):
                transfer_action = "COPY"
            auto_extract = bool(data.get("auto_extract", True))
            delete_after = bool(data.get("delete_parts_on_pc_after_extract", False))
            archive_password = data.get("archive_password") or None
            transport = str(data.get("transport") or ("USB" if self.client_address[0].startswith("127.") else "LAN"))

            staging_dir = self.state.staging_root / group_name
            extract_dir = self.state.extract_root / group_name
            staging_dir.mkdir(parents=True, exist_ok=True)

            parts_map: Dict[str, PartRecord] = {}
            for idx, item in enumerate(data.get("parts", []), start=1):
                pname = os.path.basename(str(item["part_name"]))
                parts_map[pname] = PartRecord(
                    part_name=pname,
                    part_index=int(item.get("part_index", idx)),
                    size_bytes=int(item.get("size_bytes", 0)),
                    expected_sha256=(str(item["sha256"]).lower() if item.get("sha256") else None),
                )

            batch = BatchSession(
                batch_id=batch_id,
                group_name=group_name,
                transfer_action=transfer_action,
                auto_extract=auto_extract,
                delete_parts_on_pc_after_extract=delete_after,
                archive_password=archive_password,
                transport=transport,
                staging_dir=staging_dir,
                extract_dir=extract_dir,
                parts=parts_map,
            )
            with self.state.lock:
                self.state.batches[batch_id] = batch
            self.state.emit("batch_created", batch.to_dict())
            self._send_json(HTTPStatus.CREATED, batch.to_dict())
            return

        # POST /api/v1/batches/{batch_id}/extract
        if len(segs) == 5 and segs[:3] == ["api", "v1", "batches"] and segs[4] == "extract":
            batch_id = segs[3]
            body = self._read_json_body()
            pw = body.get("password")
            with self.state.lock:
                batch = self.state.batches.get(batch_id)
            if not batch:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "batch_not_found"})
                return
            with batch.lock:
                batch.status = "EXTRACTING"
            threading.Thread(
                target=self.state.run_extraction,
                args=(batch_id, pw),
                name=f"extract-manual-{batch_id}",
                daemon=True,
            ).start()
            self._send_json(HTTPStatus.ACCEPTED, batch.to_dict())
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_PUT(self) -> None:
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        segs = [unquote(s) for s in parsed.path.strip("/").split("/") if s]

        # PUT /api/v1/batches/{batch_id}/parts/{part_name}
        if len(segs) == 6 and segs[:3] == ["api", "v1", "batches"] and segs[4] == "parts":
            batch_id = segs[3]
            part_name = os.path.basename(segs[5])
            with self.state.lock:
                batch = self.state.batches.get(batch_id)
            if not batch:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "batch_not_found"})
                return

            content_len = int(self.headers.get("Content-Length", "0"))
            offset = int(self.headers.get("X-Offset", "0"))
            overwrite = self.headers.get("X-Overwrite", "false").lower() == "true"
            header_sha = self.headers.get("X-Expected-SHA256")

            target = batch.staging_dir / part_name
            with batch.lock:
                rec = batch.parts.get(part_name)
                if rec is None:
                    rec = PartRecord(
                        part_name=part_name,
                        part_index=len(batch.parts) + 1,
                        size_bytes=offset + content_len,
                    )
                    batch.parts[part_name] = rec
                if header_sha:
                    rec.expected_sha256 = header_sha.lower()
                if overwrite or offset == 0:
                    if target.exists():
                        target.unlink()
                    offset = 0
                rec.status = "RECEIVING"
                rec.error_detail = ""

            mode = "r+b" if (offset > 0 and target.exists()) else "wb"
            incremental_hash = hashlib.sha256() if offset == 0 else None
            with open(target, mode) as fh:
                if offset > 0:
                    fh.seek(offset)
                remaining = content_len
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    if incremental_hash is not None:
                        incremental_hash.update(chunk)
                    remaining -= len(chunk)
                    with batch.lock:
                        rec.received_bytes = fh.tell()

            final_size = target.stat().st_size
            digest = (
                incremental_hash.hexdigest()
                if incremental_hash is not None
                else compute_file_sha256(target)
            )

            auto_trigger_extract = False
            with batch.lock:
                rec.received_bytes = final_size
                rec.actual_sha256 = digest
                expected = rec.expected_sha256
                if expected and digest.lower() != expected.lower():
                    rec.status = "CORRUPT"
                    rec.error_detail = f"SHA-256 mismatch (expected {expected[:12]}..., got {digest[:12]}...)"
                    if part_name not in batch.corrupt_parts:
                        batch.corrupt_parts.append(part_name)
                    batch.status = "CORRUPT_PARTS"
                    self.state.emit("part_corrupt", batch.to_dict())
                    self._send_json(
                        HTTPStatus.UNPROCESSABLE_ENTITY,
                        {
                            "part_name": part_name,
                            "received_bytes": final_size,
                            "sha256": digest,
                            "verified": False,
                            "reason": "sha256_mismatch",
                        },
                    )
                    return

                rec.status = "VERIFIED"
                if part_name in batch.corrupt_parts:
                    batch.corrupt_parts.remove(part_name)

                all_verified = all(p.status == "VERIFIED" for p in batch.parts.values())
                if all_verified:
                    if batch.auto_extract:
                        batch.status = "READY_TO_EXTRACT"
                        auto_trigger_extract = True
                    else:
                        batch.status = "COMPLETED"

            self.state.emit("part_verified", {"batch_id": batch_id, "part_name": part_name, "sha256": digest})

            # Run extraction asynchronously on a background thread so multi-hour 90 GB+ extractions
            # never block or time out the mobile HTTP upload socket! Mobile polls `GET /api/v1/batches/{id}`
            # until extraction completes.
            if auto_trigger_extract:
                threading.Thread(
                    target=self.state.run_extraction,
                    args=(batch_id,),
                    name=f"extract-{batch_id}",
                    daemon=True,
                ).start()

            self._send_json(
                HTTPStatus.OK,
                {
                    "part_name": part_name,
                    "received_bytes": final_size,
                    "sha256": digest,
                    "verified": True,
                    "batch_status": batch.status,
                    "can_delete_mobile_source": batch.can_delete_mobile_source,
                    "extraction": None,
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_DELETE(self) -> None:
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        segs = [unquote(s) for s in parsed.path.strip("/").split("/") if s]

        # DELETE /api/v1/batches/{batch_id}/parts/{part_name}
        # Deletes the broken volume on PC right before Mobile resends it cleanly
        if len(segs) == 6 and segs[:3] == ["api", "v1", "batches"] and segs[4] == "parts":
            batch_id = segs[3]
            part_name = os.path.basename(segs[5])
            deleted = self.state.delete_corrupt_part_on_pc(batch_id, part_name)
            if not deleted:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "part_or_batch_not_found"})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "deleted": True,
                    "batch_id": batch_id,
                    "part_name": part_name,
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})


class ReceiverServer:
    """Lifecycle wrapper around the background HTTP receiver thread."""

    def __init__(
        self,
        state: ReceiverState,
        host: str = "0.0.0.0",
        port: int = 54820,
    ) -> None:
        self.state = state
        self.host = host
        self.port = port
        self._httpd: Optional[_TessuraHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def bound_port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self.port

    def start(self) -> int:
        if self._httpd is not None:
            return self.bound_port
        self._httpd = _TessuraHTTPServer((self.host, self.port), self.state)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="tessura-pc-receiver",
            daemon=True,
        )
        self._thread.start()
        return self.bound_port

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
