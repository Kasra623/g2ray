package com.tessura.mobile.transfer

import com.tessura.mobile.engine.DownloadTask
import com.tessura.mobile.engine.SegmentedDownloadEngine
import com.tessura.mobile.engine.TransferAction
import com.tessura.mobile.engine.TransportMode
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.TimeUnit
import kotlin.random.Random

data class PcPairingConfig(
    val host: String,
    val port: Int = 54820,
    val pcName: String = "TESSURA-PC",
    val token: String = "",
    val transport: TransportMode = TransportMode.USB
) {
    val baseUrl: String
        get() = if (transport == TransportMode.USB) {
            // Over USB cable with `adb reverse tcp:54820 tcp:54820`, 127.0.0.1 tunnels directly over USB!
            "http://127.0.0.1:$port"
        } else {
            "http://$host:$port"
        }

    companion object {
        fun fromQrJson(rawJson: String): PcPairingConfig {
            val obj = JSONObject(rawJson)
            return PcPairingConfig(
                host = obj.getString("host"),
                port = obj.optInt("port", 54820),
                pcName = obj.optString("pc_name", "TESSURA-PC"),
                token = obj.optString("token", ""),
                transport = TransportMode.LAN
            )
        }
    }
}

data class EstimatedSpeedMeasurement(
    val transport: TransportMode,
    val megabytesPerSec: Double,
    val megabitsPerSec: Double,
    val elapsedMs: Double
) {
    fun estimateEtaSeconds(totalBytes: Long): Long {
        if (megabytesPerSec <= 0.0) return 0L
        val bps = megabytesPerSec * 1024.0 * 1024.0
        return (totalBytes / bps).toLong()
    }
}

data class BatchSyncOutcome(
    val batchId: String,
    val status: String, // "EXTRACTED" | "COMPLETED" | "CORRUPT_PARTS" | "PASSWORD_REQUIRED" | "WRONG_PASSWORD" | "ERROR"
    val corruptParts: List<String>,
    val canDeleteMobileSource: Boolean,
    val errorDetail: String
)

/**
 * Mobile -> PC Transfer, Speed-Test, Checksum Verification & Corrupt-Part Resend Client.
 */
class PcTransferClient {
    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .writeTimeout(0, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .build()

    /**
     * Verify connection to PC (either via USB `adb reverse` on 127.0.0.1 or LAN IP from QR).
     */
    suspend fun checkPcStatus(config: PcPairingConfig): Result<String> = withContext(Dispatchers.IO) {
        runCatching {
            val req = Request.Builder()
                .url("${config.baseUrl}/api/v1/status")
                .header("X-Tessura-Token", config.token)
                .get()
                .build()
            http.newCall(req).execute().use { resp ->
                if (resp.code == 401) {
                    throw IOException("Pairing token mismatch. Re-scan QR or refresh USB connection.")
                }
                if (!resp.isSuccessful) {
                    throw IOException("PC unreachable (HTTP ${resp.code})")
                }
                val obj = JSONObject(resp.body?.string() ?: "{}")
                obj.optString("pc_name", config.pcName)
            }
        }.recoverCatching { err ->
            if (config.transport == TransportMode.USB) {
                throw IOException(
                    "USB tunnel not detected on port ${config.port}. Connect USB cable, enable 'USB Debugging' " +
                        "in Android Developer Options, and click 'Check USB & Enable Tunnel' on Tessura PC.",
                    err
                )
            } else {
                throw err
            }
        }
    }

    /**
     * On-demand Speed Benchmark — called ONLY when the user taps:
     *   - "Check Estimated Speed" (in LAN Connect mode)
     *   - "Test USB Send Speed" (in USB Cable mode)
     */
    suspend fun measureSendSpeed(
        config: PcPairingConfig,
        probeMegabytes: Int = 16
    ): Result<EstimatedSpeedMeasurement> = withContext(Dispatchers.IO) {
        runCatching {
            val totalBytes = probeMegabytes.coerceIn(4, 64).toLong() * 1024L * 1024L
            val chunk = Random.Default.nextBytes(256 * 1024)

            val streamBody = object : RequestBody() {
                override fun contentType() = "application/octet-stream".toMediaType()
                override fun contentLength(): Long = totalBytes
                override fun writeTo(sink: BufferedSink) {
                    var sent = 0L
                    while (sent < totalBytes) {
                        val step = minOf(chunk.size.toLong(), totalBytes - sent).toInt()
                        sink.write(chunk, 0, step)
                        sent += step
                    }
                }
            }

            val req = Request.Builder()
                .url("${config.baseUrl}/api/v1/speedtest/upload")
                .header("X-Tessura-Token", config.token)
                .post(streamBody)
                .build()

            http.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("Speed probe failed (HTTP ${resp.code})")
                val json = JSONObject(resp.body?.string() ?: "{}")
                EstimatedSpeedMeasurement(
                    transport = config.transport,
                    megabytesPerSec = json.optDouble("megabytes_per_sec", 0.0),
                    megabitsPerSec = json.optDouble("megabits_per_sec", 0.0),
                    elapsedMs = json.optDouble("elapsed_ms", 0.0)
                )
            }
        }
    }

    /**
     * Transfer all selected parts of a multi-part archive (`robloxpart01..N`) to PC,
     * verify SHA-256 per part, auto-extract on PC with optional password, and if `CUT_TO_PC`
     * was selected, delete mobile source files ONLY when PC confirms `can_delete_mobile_source == true`.
     */
    suspend fun transferBatchToPc(
        config: PcPairingConfig,
        groupName: String,
        parts: List<DownloadTask>,
        action: TransferAction,
        autoExtract: Boolean,
        archivePassword: String?,
        onProgress: (partName: String, sentBytes: Long, totalBytes: Long) -> Unit = { _, _, _ -> }
    ): Result<BatchSyncOutcome> = withContext(Dispatchers.IO) {
        runCatching {
            val batchId = UUID.randomUUID().toString()
            val partsJson = JSONArray()

            parts.forEachIndexed { idx, task ->
                val sha = task.sha256Hex ?: SegmentedDownloadEngine.computeFileSha256(task.targetFile).also {
                    task.sha256Hex = it
                }
                partsJson.put(
                    JSONObject().apply {
                        put("part_name", task.fileName)
                        put("part_index", task.partDescriptor?.partNumber ?: (idx + 1))
                        put("size_bytes", task.targetFile.length())
                        put("sha256", sha)
                    }
                )
            }

            val createBody = JSONObject().apply {
                put("batch_id", batchId)
                put("group_name", groupName)
                put("transfer_action", if (action == TransferAction.CUT_TO_PC) "CUT" else "COPY")
                put("auto_extract", autoExtract)
                put("archive_password", archivePassword ?: JSONObject.NULL)
                put("transport", config.transport.name)
                put("parts", partsJson)
            }

            val createReq = Request.Builder()
                .url("${config.baseUrl}/api/v1/batches")
                .header("X-Tessura-Token", config.token)
                .post(createBody.toString().toRequestBody("application/json".toMediaType()))
                .build()

            http.newCall(createReq).execute().use { resp ->
                if (!resp.isSuccessful) {
                    throw IOException("Failed to create PC transfer batch (HTTP ${resp.code})")
                }
            }

            var lastOutcome: BatchSyncOutcome? = null
            for (task in parts) {
                task.pcSyncStatus = "Sending"
                lastOutcome = uploadPartWithResume(
                    config = config,
                    batchId = batchId,
                    file = task.targetFile,
                    partName = task.fileName,
                    expectedSha256 = task.sha256Hex!!,
                    overwrite = false,
                    onProgress = onProgress
                )
                task.pcSyncStatus = if (lastOutcome.corruptParts.contains(task.fileName)) {
                    "Corrupt - Resend Ready"
                } else {
                    "Verified"
                }
            }

            val finalState = awaitBatchTerminalState(config, batchId)
            if (action == TransferAction.CUT_TO_PC && finalState.canDeleteMobileSource) {
                for (task in parts) {
                    if (task.targetFile.exists()) {
                        task.targetFile.delete()
                    }
                    task.pcSyncStatus = if (autoExtract) "Cut & Extracted on PC" else "Cut to PC"
                }
            } else if (finalState.status == "EXTRACTED") {
                parts.forEach { it.pcSyncStatus = "Copied & Extracted on PC" }
            } else if (finalState.corruptParts.isNotEmpty()) {
                for (task in parts) {
                    if (finalState.corruptParts.any { it.equals(task.fileName, ignoreCase = true) }) {
                        task.pcSyncStatus = "Corrupt - Resend Ready"
                    }
                }
            }

            finalState
        }
    }

    /**
     * Corrupt Volume Repair Workflow (e.g. `eldenringpart05.rar` failed WinRAR / 7-Zip checksum on PC):
     *   1. Calls `DELETE /api/v1/batches/{batchId}/parts/{partName}` to delete the broken file on PC.
     *   2. Re-computes fresh local SHA-256 on phone and streams a clean overwrite copy of ONLY that part.
     *   3. Triggers `/extract` on PC to re-extract the full archive and cleans up mobile parts if in `CUT_TO_PC` mode.
     */
    suspend fun deleteCorruptOnPcResendAndExtract(
        config: PcPairingConfig,
        batchId: String,
        corruptTasks: List<DownloadTask>,
        allBatchTasks: List<DownloadTask>,
        action: TransferAction,
        passwordOverride: String? = null,
        onProgress: (partName: String, sentBytes: Long, totalBytes: Long) -> Unit = { _, _, _ -> }
    ): Result<BatchSyncOutcome> = withContext(Dispatchers.IO) {
        runCatching {
            for (badTask in corruptTasks) {
                val encodedPart = URLEncoder.encode(badTask.fileName, "UTF-8").replace("+", "%20")

                // 1. Delete broken part on PC
                val delReq = Request.Builder()
                    .url("${config.baseUrl}/api/v1/batches/$batchId/parts/$encodedPart")
                    .header("X-Tessura-Token", config.token)
                    .delete()
                    .build()
                http.newCall(delReq).execute().close()

                // 2. Re-hash & re-upload fresh copy from phone
                val freshSha = SegmentedDownloadEngine.computeFileSha256(badTask.targetFile)
                badTask.sha256Hex = freshSha
                badTask.pcSyncStatus = "Resending"
                uploadPartWithResume(
                    config = config,
                    batchId = batchId,
                    file = badTask.targetFile,
                    partName = badTask.fileName,
                    expectedSha256 = freshSha,
                    overwrite = true,
                    onProgress = onProgress
                )
            }

            // 3. Await async extraction (or re-trigger if needed)
            val current = awaitBatchTerminalState(config, batchId)
            val finalOutcome = if (current.status != "EXTRACTED" && current.status != "CORRUPT_PARTS") {
                val bodyJson = JSONObject().apply {
                    if (!passwordOverride.isNullOrEmpty()) put("password", passwordOverride)
                }
                val extReq = Request.Builder()
                    .url("${config.baseUrl}/api/v1/batches/$batchId/extract")
                    .header("X-Tessura-Token", config.token)
                    .post(bodyJson.toString().toRequestBody("application/json".toMediaType()))
                    .build()
                http.newCall(extReq).execute().close()
                awaitBatchTerminalState(config, batchId)
            } else {
                current
            }

            if (action == TransferAction.CUT_TO_PC && finalOutcome.canDeleteMobileSource) {
                for (t in allBatchTasks) {
                    if (t.targetFile.exists()) t.targetFile.delete()
                    t.pcSyncStatus = "Cut & Extracted on PC"
                }
            }
            finalOutcome
        }
    }

    private fun uploadPartWithResume(
        config: PcPairingConfig,
        batchId: String,
        file: File,
        partName: String,
        expectedSha256: String,
        overwrite: Boolean,
        onProgress: (String, Long, Long) -> Unit
    ): BatchSyncOutcome {
        val encodedPart = URLEncoder.encode(partName, "UTF-8").replace("+", "%20")
        val totalLen = file.length()

        var offset = 0L
        if (!overwrite) {
            val headReq = Request.Builder()
                .url("${config.baseUrl}/api/v1/batches/$batchId/parts/$encodedPart")
                .header("X-Tessura-Token", config.token)
                .head()
                .build()
            http.newCall(headReq).execute().use { resp ->
                if (resp.isSuccessful) {
                    val onDisk = resp.header("X-Received-Bytes")?.toLongOrNull() ?: 0L
                    if (onDisk in 1 until totalLen) {
                        offset = onDisk
                    }
                }
            }
        }

        val remaining = totalLen - offset
        val body = object : RequestBody() {
            override fun contentType() = "application/octet-stream".toMediaType()
            override fun contentLength(): Long = remaining
            override fun writeTo(sink: BufferedSink) {
                RandomAccessFile(file, "r").use { raf ->
                    raf.seek(offset)
                    val buf = ByteArray(256 * 1024)
                    var sent = offset
                    while (sent < totalLen) {
                        val r = raf.read(buf)
                        if (r <= 0) break
                        sink.write(buf, 0, r)
                        sent += r
                        onProgress(partName, sent, totalLen)
                    }
                }
            }
        }

        val putReq = Request.Builder()
            .url("${config.baseUrl}/api/v1/batches/$batchId/parts/$encodedPart")
            .header("X-Tessura-Token", config.token)
            .header("X-Offset", offset.toString())
            .header("X-Overwrite", overwrite.toString())
            .header("X-Expected-SHA256", expectedSha256)
            .put(body)
            .build()

        http.newCall(putReq).execute().use { resp ->
            val json = JSONObject(resp.body?.string() ?: "{}")
            if (resp.code == 422) {
                return BatchSyncOutcome(
                    batchId = batchId,
                    status = "CORRUPT_PARTS",
                    corruptParts = listOf(partName),
                    canDeleteMobileSource = false,
                    errorDetail = "SHA-256 mismatch on $partName"
                )
            }
            if (!resp.isSuccessful) {
                throw IOException("Failed uploading $partName (HTTP ${resp.code})")
            }
            val extraction = json.optJSONObject("extraction")
            val corruptArr = extraction?.optJSONArray("corrupt_parts")
            val corruptList = mutableListOf<String>()
            if (corruptArr != null) {
                for (i in 0 until corruptArr.length()) corruptList.add(corruptArr.getString(i))
            }
            return BatchSyncOutcome(
                batchId = batchId,
                status = json.optString("batch_status", "RECEIVING"),
                corruptParts = corruptList,
                canDeleteMobileSource = json.optBoolean("can_delete_mobile_source", false),
                errorDetail = extraction?.optString("error_detail", "") ?: ""
            )
        }
    }

    /**
     * Polls `GET /api/v1/batches/{batchId}` while PC is extracting a large (e.g. 90 GB+) archive,
     * so socket read timeouts never interrupt overnight extractions!
     */
    private suspend fun awaitBatchTerminalState(config: PcPairingConfig, batchId: String): BatchSyncOutcome {
        while (true) {
            val state = fetchBatchState(config, batchId)
            if (state.status !in listOf("RECEIVING", "READY_TO_EXTRACT", "EXTRACTING")) {
                return state
            }
            delay(1500)
        }
    }

    private fun fetchBatchState(config: PcPairingConfig, batchId: String): BatchSyncOutcome {
        val req = Request.Builder()
            .url("${config.baseUrl}/api/v1/batches/$batchId")
            .header("X-Tessura-Token", config.token)
            .get()
            .build()
        http.newCall(req).execute().use { resp ->
            val obj = JSONObject(resp.body?.string() ?: "{}")
            return parseBatchOutcome(batchId, obj)
        }
    }

    private fun parseBatchOutcome(batchId: String, obj: JSONObject): BatchSyncOutcome {
        val arr = obj.optJSONArray("corrupt_parts")
        val corrupt = mutableListOf<String>()
        if (arr != null) {
            for (i in 0 until arr.length()) corrupt.add(arr.getString(i))
        }
        return BatchSyncOutcome(
            batchId = batchId,
            status = obj.optString("status", "UNKNOWN"),
            corruptParts = corrupt,
            canDeleteMobileSource = obj.optBoolean("can_delete_mobile_source", false),
            errorDetail = obj.optString("error_detail", "")
        )
    }
}
