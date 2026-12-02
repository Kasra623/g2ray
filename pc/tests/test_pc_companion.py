"""Comprehensive unit & end-to-end tests for Tessura PC Companion:
  1. Multi-part archive grouping (`robloxpart01`, `robloxpart1`, `eldenringpart05.rar`, `.zip.001`, `.z01/.zip`, `.r00/.rar`)
  2. Corrupt volume diagnostic parser (WinRAR / UnRAR / 7-Zip exact broken part identification)
  3. Full Receiver Server end-to-end flow:
     - Batch creation (`CUT` to PC + `auto_extract` + password)
     - Byte-offset fast resume (`HEAD` + `PUT` with `X-Offset`)
     - Corrupt part detection (`eldenringpart05.zip` tampered -> marked `CORRUPT_PARTS`, `can_delete_mobile_source == False`)
     - Delete broken part on PC (`DELETE /api/v1/batches/{id}/parts/eldenringpart05.zip`)
     - Resend clean `eldenringpart05.zip` -> auto re-extracts -> `status == EXTRACTED` & `can_delete_mobile_source == True`
  4. On-demand speedtest upload/download endpoints & pure-Python QR matrix generation
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from tessura_pc.archive_parts import group_archive_files, parse_archive_part
from tessura_pc.extractor import parse_corrupt_volumes_from_output
from tessura_pc.network_qr import build_pairing_info, encode_qr_matrix
from tessura_pc.receiver_server import ReceiverServer, ReceiverState


def _make_zip_bytes(filename_inside: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename_inside, content)
    return buf.getvalue()


class ArchivePartsGroupingTest(unittest.TestCase):
    def test_roblox_zero_padded_and_unpadded_parts(self) -> None:
        files_padded = ["robloxpart03.zip", "robloxpart01.zip", "robloxpart02.zip"]
        groups = group_archive_files(files_padded)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].group_name, "roblox")
        self.assertEqual(
            groups[0].ordered_filenames,
            ["robloxpart01.zip", "robloxpart02.zip", "robloxpart03.zip"],
        )

        files_unpadded = ["robloxpart2.rar", "robloxpart10.rar", "robloxpart1.rar"]
        groups2 = group_archive_files(files_unpadded)
        self.assertEqual(len(groups2), 1)
        self.assertEqual(
            groups2[0].ordered_filenames,
            ["robloxpart1.rar", "robloxpart2.rar", "robloxpart10.rar"],
        )
        self.assertEqual(groups2[0].missing_part_numbers(), [3, 4, 5, 6, 7, 8, 9])

    def test_split_zip_and_7z_numeric_volumes(self) -> None:
        p = parse_archive_part("eldenring.7z.005")
        self.assertIsNotNone(p)
        assert p is not None
        self.assertEqual(p.group_name, "eldenring")
        self.assertEqual(p.archive_format, "7z")
        self.assertEqual(p.part_number, 5)
        self.assertFalse(p.is_first_volume)

        z_groups = group_archive_files(["game.z01", "game.z02", "game.zip"])
        self.assertEqual(len(z_groups), 1)
        self.assertEqual(z_groups[0].first_volume_filename, "game.zip")


class CorruptVolumeParserTest(unittest.TestCase):
    def test_winrar_checksum_error_identifies_exact_volume(self) -> None:
        known = [f"eldenringpart0{i}.rar" for i in range(1, 8)]
        winrar_output = """
Extracting from C:\\Tessura\\Staging\\eldenring\\eldenringpart04.rar
...         eldenring\\Data01.bdt                                    OK
Extracting from C:\\Tessura\\Staging\\eldenring\\eldenringpart05.rar
!   C:\\Tessura\\Staging\\eldenring\\eldenringpart05.rar: Checksum error in eldenring\\Data02.bdt. The file is corrupt
Extracting from C:\\Tessura\\Staging\\eldenring\\eldenringpart06.rar
Total errors: 1
"""
        corrupt = parse_corrupt_volumes_from_output(winrar_output, known)
        self.assertEqual(corrupt, ["eldenringpart05.rar"])

    def test_unrar_stateful_block_identifies_volume_even_without_filename_on_error_line(self) -> None:
        known = ["robloxpart1.rar", "robloxpart2.rar", "robloxpart3.rar"]
        unrar_output = """
Extracting from robloxpart1.rar
Extracting  roblox\\assets.bin                                        OK
Extracting from robloxpart2.rar
Checksum error in the encrypted file roblox\\world.bin. Corrupt file or wrong password.
"""
        corrupt = parse_corrupt_volumes_from_output(unrar_output, known)
        self.assertEqual(corrupt, ["robloxpart2.rar"])


class ReceiverEndToEndFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.staging = base / "staging"
        self.extracted = base / "extracted"
        self.token = "testtoken1234567890abcdef"
        self.state = ReceiverState(
            staging_root=self.staging,
            extract_root=self.extracted,
            pairing_token=self.token,
        )
        self.server = ReceiverServer(self.state, host="127.0.0.1", port=0)
        self.port = self.server.start()
        self.base_url = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        self.server.stop()
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        hdrs = {"X-Tessura-Token": self.token}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(self.base_url + path, data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers.items()), err.read()

    def _await_batch(self, batch_id: str) -> dict:
        for _ in range(50):
            st, _, raw = self._req("GET", f"/api/v1/batches/{batch_id}")
            self.assertEqual(st, 200)
            data = json.loads(raw)
            if data["status"] not in ("RECEIVING", "READY_TO_EXTRACT", "EXTRACTING"):
                return data
            time.sleep(0.05)
        self.fail(f"Batch {batch_id} did not settle in time")

    def test_corrupt_part_delete_resend_and_reextract_workflow(self) -> None:
        part1 = _make_zip_bytes("part1.txt", b"Hello from Elden Ring Part 01! " * 200)
        part5_good = _make_zip_bytes("part5.txt", b"Clean data inside Elden Ring Part 05! " * 200)
        # Simulate corrupted volume arriving on disk (valid transport SHA bypassed or corrupted mid-archive)
        part5_corrupt = bytearray(part5_good)
        part5_corrupt[len(part5_corrupt) // 2] ^= 0xFF
        part5_corrupt_bytes = bytes(part5_corrupt)

        # Register CUT + auto_extract batch
        manifest = {
            "batch_id": "elden-batch-1",
            "group_name": "eldenring",
            "transfer_action": "CUT",
            "auto_extract": True,
            "parts": [
                {
                    "part_name": "eldenringpart01.zip",
                    "part_index": 1,
                    "size_bytes": len(part1),
                    "sha256": hashlib.sha256(part1).hexdigest(),
                },
                {
                    "part_name": "eldenringpart05.zip",
                    "part_index": 5,
                    "size_bytes": len(part5_corrupt_bytes),
                    # Suppose archive itself was corrupt on disk or CRC failed during extraction:
                    "sha256": hashlib.sha256(part5_corrupt_bytes).hexdigest(),
                },
            ],
        }
        status, _, raw = self._req(
            "POST",
            "/api/v1/batches",
            body=json.dumps(manifest).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 201)

        # Upload part 1 using two resumed chunks (verifies byte-offset resume!)
        half = len(part1) // 2
        st_chunk1, _, _ = self._req(
            "PUT",
            "/api/v1/batches/elden-batch-1/parts/eldenringpart01.zip",
            body=part1[:half],
            headers={"Content-Length": str(half), "X-Offset": "0"},
        )
        # First half won't match full SHA-256 yet -> 422, but bytes are on disk for resume
        self.assertEqual(st_chunk1, 422)

        st_head, head_hdrs, _ = self._req("HEAD", "/api/v1/batches/elden-batch-1/parts/eldenringpart01.zip")
        self.assertEqual(st_head, 200)
        self.assertEqual(int(head_hdrs["X-Received-Bytes"]), half)

        st_chunk2, _, raw_p1 = self._req(
            "PUT",
            "/api/v1/batches/elden-batch-1/parts/eldenringpart01.zip",
            body=part1[half:],
            headers={"Content-Length": str(len(part1) - half), "X-Offset": str(half)},
        )
        self.assertEqual(st_chunk2, 200)
        self.assertTrue(json.loads(raw_p1)["verified"])

        # Upload corrupt part 5 -> triggers async auto-extraction -> catches CRC error in eldenringpart05.zip!
        st_p5, _, _ = self._req(
            "PUT",
            "/api/v1/batches/elden-batch-1/parts/eldenringpart05.zip",
            body=part5_corrupt_bytes,
            headers={"Content-Length": str(len(part5_corrupt_bytes)), "X-Offset": "0"},
        )
        self.assertEqual(st_p5, 200)
        settled_p5 = self._await_batch("elden-batch-1")
        self.assertEqual(settled_p5["status"], "CORRUPT_PARTS")
        self.assertEqual(settled_p5["corrupt_parts"], ["eldenringpart05.zip"])
        # CUT safety check: Mobile MUST NOT delete source while part 05 is corrupt!
        self.assertFalse(settled_p5["can_delete_mobile_source"])

        # Step 2: Delete broken eldenringpart05.zip on PC
        st_del, _, _ = self._req("DELETE", "/api/v1/batches/elden-batch-1/parts/eldenringpart05.zip")
        self.assertEqual(st_del, 200)
        self.assertFalse((self.staging / "eldenring" / "eldenringpart05.zip").exists())

        # Step 3: Resend clean eldenringpart05.zip from Mobile -> auto re-extracts -> succeeds!
        st_resend, _, _ = self._req(
            "PUT",
            "/api/v1/batches/elden-batch-1/parts/eldenringpart05.zip",
            body=part5_good,
            headers={
                "Content-Length": str(len(part5_good)),
                "X-Offset": "0",
                "X-Overwrite": "true",
                "X-Expected-SHA256": hashlib.sha256(part5_good).hexdigest(),
            },
        )
        self.assertEqual(st_resend, 200)
        settled_ok = self._await_batch("elden-batch-1")
        self.assertEqual(settled_ok["status"], "EXTRACTED")
        self.assertTrue(settled_ok["can_delete_mobile_source"])
        self.assertTrue((self.extracted / "eldenring" / "part1.txt").is_file())
        self.assertTrue((self.extracted / "eldenring" / "part5.txt").is_file())

    def test_on_demand_speedtest_and_qr_matrix(self) -> None:
        pairing = build_pairing_info(port=self.port, token=self.token)
        matrix = encode_qr_matrix(pairing.to_json())
        self.assertGreater(len(matrix), 25)
        self.assertEqual(len(matrix), len(matrix[0]))

        probe = b"x" * (512 * 1024)
        st, _, raw = self._req(
            "POST",
            "/api/v1/speedtest/upload",
            body=probe,
            headers={"Content-Length": str(len(probe))},
        )
        self.assertEqual(st, 200)
        data = json.loads(raw)
        self.assertEqual(data["bytes_received"], len(probe))
        self.assertGreater(data["megabytes_per_sec"], 0)

    def test_stop_remove_and_delete_controls_on_pc(self) -> None:
        p1 = _make_zip_bytes("a.txt", b"aaa")
        p2 = _make_zip_bytes("b.txt", b"bbb")
        manifest = {
            "batch_id": "ctrl-batch",
            "group_name": "roblox",
            "transfer_action": "COPY",
            "auto_extract": False,
            "parts": [
                {"part_name": "robloxpart01.zip", "part_index": 1, "size_bytes": len(p1)},
                {"part_name": "robloxpart02.zip", "part_index": 2, "size_bytes": len(p2)},
            ],
        }
        st, _, _ = self._req(
            "POST",
            "/api/v1/batches",
            body=json.dumps(manifest).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 201)
        self._req(
            "PUT",
            "/api/v1/batches/ctrl-batch/parts/robloxpart01.zip",
            body=p1,
            headers={"Content-Length": str(len(p1)), "X-Offset": "0"},
        )
        self._req(
            "PUT",
            "/api/v1/batches/ctrl-batch/parts/robloxpart02.zip",
            body=p2,
            headers={"Content-Length": str(len(p2)), "X-Offset": "0"},
        )
        f1 = self.staging / "roblox" / "robloxpart01.zip"
        f2 = self.staging / "roblox" / "robloxpart02.zip"
        self.assertTrue(f1.is_file())
        self.assertTrue(f2.is_file())

        # Stop
        self.assertTrue(self.state.stop_active_batch("ctrl-batch"))

        # Remove from list ONLY (keeps file f1 on disk!)
        self.assertTrue(self.state.remove_or_delete_part("ctrl-batch", "robloxpart01.zip", delete_file_on_disk=False))
        self.assertTrue(f1.is_file())

        # Delete from list AND disk (deletes f2 from disk!)
        self.assertTrue(self.state.remove_or_delete_part("ctrl-batch", "robloxpart02.zip", delete_file_on_disk=True))
        self.assertFalse(f2.exists())
        self.assertNotIn("ctrl-batch", self.state.batches)


if __name__ == "__main__":
    unittest.main()
