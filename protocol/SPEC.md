# Tessura Mobile <-> PC Transfer & Verification Protocol

Tessura uses a single TCP + HTTP/JSON + binary streaming protocol on a configurable port (default `54820`).
The exact same protocol works over:
1. **LAN (Wi-Fi / Ethernet)**: Mobile connects directly to `http://<pc_lan_ip>:54820` scanned from the PC QR code.
2. **USB Cable (ADB)**: PC runs `adb reverse tcp:54820 tcp:54820` (or `adb forward`), allowing Mobile to connect to `http://127.0.0.1:54820` at full USB 2.0/3.0 throughput with zero Wi-Fi interference.

## Authentication
Every pairing session generates a 128-bit pairing token included in the QR payload and exchanged over USB handshake.
All endpoints require header:
`X-Tessura-Token: <token>`

### QR Pairing Payload (JSON)
```json
{
  "app": "tessura",
  "version": 1,
  "host": "192.168.1.42",
  "port": 54820,
  "pc_name": "DESKTOP-PC",
  "token": "a94f82c10e7b4d319c28e501f6308d12"
}
```

---

## Endpoints

### 1. `GET /api/v1/status`
Health check, PC disk space, capabilities (7-Zip / UnRAR availability), and connection mode recognition.

Response `200 OK`:
```json
{
  "app": "tessura-pc",
  "version": "1.0.0",
  "pc_name": "DESKTOP-PC",
  "free_space_bytes": 184290181120,
  "staging_dir": "C:\\Users\\User\\Downloads\\Tessura\\Staging",
  "extract_dir": "C:\\Users\\User\\Downloads\\Tessura\\Extracted",
  "extractors": ["7z", "unrar", "zipfile"]
}
```

### 2. `POST /api/v1/speedtest/upload` & `GET /api/v1/speedtest/download?bytes=16777216`
On-demand bandwidth estimation (never runs automatically in the background; runs only when the user clicks **Check Estimated Speed** for LAN or **Test USB Send Speed** for USB).
- `POST /api/v1/speedtest/upload`: Mobile streams N megabytes of buffer chunks; PC measures exact receive wall-clock time and returns `mbps`, `bytes_per_sec`, and `elapsed_ms`.
- Supports estimating exact transfer ETA for the selected multi-part archive set.

### 3. `POST /api/v1/batches`
Registers a new multi-part archive transfer batch (e.g. `roblox` or `eldenring` parts).

Request JSON:
```json
{
  "batch_id": "b7e2d1a0-914c-4c3a-9d31-81a02c1b0001",
  "group_name": "eldenring",
  "transfer_action": "CUT",
  "auto_extract": true,
  "delete_parts_on_pc_after_extract": false,
  "archive_password": "optional-password-or-null",
  "transport": "USB",
  "parts": [
    {
      "part_name": "eldenringpart01.rar",
      "part_index": 1,
      "size_bytes": 1073741824,
      "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    },
    {
      "part_name": "eldenringpart02.rar",
      "part_index": 2,
      "size_bytes": 1073741824,
      "sha256": "..."
    }
  ]
}
```

### 4. `HEAD /api/v1/batches/{batch_id}/parts/{part_name}`
Queries current byte offset on PC for fast resume if a cable or Wi-Fi connection dropped mid-part.
Response Headers:
- `X-Received-Bytes: <offset>`
- `X-Part-Status: PENDING | RECEIVING | VERIFIED | CORRUPT`

### 5. `PUT /api/v1/batches/{batch_id}/parts/{part_name}`
Streams raw binary bytes of a part file to PC.
Request Headers:
- `Content-Length: <remaining_bytes>`
- `X-Offset: <byte_offset>` (0 for fresh upload or resend overwrite, `>0` for resume)
- `X-Expected-SHA256: <hex_digest>` (optional if provided in batch manifest or trailing verify)
- `X-Overwrite: true | false` (`true` when resending a broken part after deleting old file on PC)

Response `200 OK`:
```json
{
  "part_name": "eldenringpart05.rar",
  "received_bytes": 1073741824,
  "sha256": "...",
  "verified": true
}
```
If SHA-256 does not match `X-Expected-SHA256`, PC marks the part `CORRUPT`, returns `422 Unprocessable Entity` with `"reason": "sha256_mismatch"`, and reports it in batch status.

### 6. `DELETE /api/v1/batches/{batch_id}/parts/{part_name}`
Deletes a broken/corrupted volume on PC immediately prior to a clean re-send from Mobile.

### 7. `POST /api/v1/batches/{batch_id}/extract`
Triggers archive integrity check + extraction on PC (or re-extraction after resending a corrupt volume).
Can supply or override `"password"` from either Mobile or PC UI.

Response `200 OK` (or streamed status via `GET /api/v1/batches/{batch_id}`):
```json
{
  "batch_id": "b7e2d1a0-914c-4c3a-9d31-81a02c1b0001",
  "status": "CORRUPT_PARTS",
  "corrupt_parts": ["eldenringpart05.rar"],
  "error_detail": "CRC failed in encrypted file in volume eldenringpart05.rar",
  "can_delete_mobile_source": false
}
```
When extraction succeeds cleanly:
```json
{
  "batch_id": "b7e2d1a0-914c-4c3a-9d31-81a02c1b0001",
  "status": "EXTRACTED",
  "corrupt_parts": [],
  "extracted_path": "C:\\Users\\User\\Downloads\\Tessura\\Extracted\\eldenring",
  "can_delete_mobile_source": true
}
```
Note on **CUT to PC**: Mobile NEVER deletes its local parts until `can_delete_mobile_source == true` (meaning every selected part passed checksum verification AND if `auto_extract` was requested, extraction finished with zero checksum/CRC errors).

### 8. `GET /api/v1/batches/{batch_id}`
Returns live progress, per-part state (`PENDING`, `RECEIVING`, `VERIFIED`, `CORRUPT`), extraction progress, any detected broken part names (`eldenringpart05.rar`), and whether a password is needed (`PASSWORD_REQUIRED`).
