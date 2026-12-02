package com.tessura.mobile.engine

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.net.URLDecoder
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import kotlin.math.min

/**
 * Tessura Segmented Multi-Connection Download Engine.
 *
 * Core mechanics (zero external UI bloat):
 *  1. Parallel HTTP Range connections (1..16 streams writing into pre-allocated RandomAccessFile).
 *  2. Dynamic in-flight segment splitting: when a worker finishes its range, it steals half of the
 *     largest remaining segment so slow tail connections never bottleneck completion.
 *  3. Fast Link-Refresh Resume: when a CDN / signed download link expires (401/403/410) for the
 *     exact same file, the user supplies the refreshed URL -> engine verifies matching Content-Length
 *     (and overlaps 4 KB boundary bytes if already partially written) and resumes seamlessly from the
 *     exact persisted byte offsets without restarting!
 *  4. Token-bucket bandwidth limiter, custom User-Agent / Referer / Cookie headers, exponential backoff,
 *     and post-download SHA-256 verification.
 *  5. Emits `onArchiveGroupReadyForPc` as soon as all selected parts of a multi-part archive complete.
 */
class SegmentedDownloadEngine(
    private val downloadDir: File,
    private val store: DownloadStateStore,
    private val onTasksUpdated: (List<DownloadTask>) -> Unit,
    private val onArchiveGroupReadyForPc: suspend (groupName: String, readyParts: List<DownloadTask>) -> Unit
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val tasks = LinkedHashMap<String, DownloadTask>()
    private val activeJobs = ConcurrentHashMap<String, Job>()

    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(45, TimeUnit.SECONDS)
        .followRedirects(true)
        .followSslRedirects(true)
        .build()

    init {
        downloadDir.mkdirs()
        for (saved in store.loadAllTasks()) {
            tasks[saved.taskId] = saved
        }
    }

    fun snapshotTasks(): List<DownloadTask> = synchronized(tasks) { tasks.values.toList() }

    /**
     * Probe remote URL (HEAD with GET Range: bytes=0-0 fallback), create segmented task, and start.
     */
    fun enqueueUrl(
        url: String,
        preferredFileName: String? = null,
        options: DownloadOptions = DownloadOptions(),
        pcRule: PcPostDownloadRule = PcPostDownloadRule()
    ) {
        scope.launch {
            val probe = probeRemoteFile(url, options)
            val finalName = preferredFileName?.trim()?.takeIf { it.isNotEmpty() } ?: probe.fileName
            val targetFile = File(downloadDir, finalName)
            val taskId = UUID.randomUUID().toString()

            val segments = buildInitialSegments(
                totalBytes = probe.contentLength,
                supportsRanges = probe.acceptsRanges,
                parallelConnections = options.parallelConnections
            )

            val task = DownloadTask(
                taskId = taskId,
                url = url,
                fileName = finalName,
                targetFile = targetFile,
                totalBytes = probe.contentLength,
                supportsRanges = probe.acceptsRanges,
                etag = probe.etag,
                lastModified = probe.lastModified,
                partDescriptor = ArchivePartDetector.parse(finalName),
                options = options,
                status = DownloadStatus.QUEUED,
                segments = segments.toMutableList(),
                pcRule = pcRule
            )

            synchronized(tasks) {
                tasks[taskId] = task
            }
            store.upsertTask(task)
            publish()
            startOrResume(taskId)
        }
    }

    /**
     * Fast Resume when the file is identical on the server/mirror, but the temporary download link changed!
     * Validates remote Content-Length + boundary byte overlap against existing partial file on phone,
     * updates the task URL, and resumes from the exact saved segment offsets.
     */
    fun refreshDownloadLinkAndResume(taskId: String, newUrl: String, onError: (String) -> Unit = {}) {
        scope.launch {
            val task = synchronized(tasks) { tasks[taskId] } ?: return@launch
            pause(taskId)

            try {
                val probe = probeRemoteFile(newUrl, task.options)
                if (task.totalBytes > 0 && probe.contentLength > 0 && probe.contentLength != task.totalBytes) {
                    onError(
                        "New link file size (${probe.contentLength} B) does not match existing partial file (${task.totalBytes} B)."
                    )
                    return@launch
                }
                if (task.downloadedBytes > 0 && !probe.acceptsRanges) {
                    onError("New link server does not support HTTP Byte-Range resume (Accept-Ranges).")
                    return@launch
                }

                // Boundary overlap byte verification (verify 4 KB already on disk matches new link bytes!)
                if (task.downloadedBytes >= 4096L && task.targetFile.exists()) {
                    val verifyStart = synchronized(task.segments) {
                        val firstProgressSeg = task.segments.firstOrNull { it.completedBytes >= 4096L }
                        firstProgressSeg?.startOffset ?: 0L
                    }
                    val ok = verifyOverlapWindow(newUrl, task.options, task.targetFile, verifyStart, 4096)
                    if (!ok) {
                        onError("Safety check failed: bytes at new link do not match the already-downloaded file.")
                        return@launch
                    }
                }

                task.url = newUrl
                task.errorMessage = null
                task.status = DownloadStatus.PAUSED
                store.upsertTask(task)
                publish()
                startOrResume(taskId)
            } catch (e: Exception) {
                onError("Failed to validate refreshed link: ${e.message}")
            }
        }
    }

    fun startOrResume(taskId: String) {
        val task = synchronized(tasks) { tasks[taskId] } ?: return
        if (activeJobs.containsKey(taskId)) return

        val job = scope.launch {
            runTask(task)
        }
        activeJobs[taskId] = job
        job.invokeOnCompletion {
            activeJobs.remove(taskId)
        }
    }

    fun pause(taskId: String) {
        activeJobs.remove(taskId)?.cancel()
        val task = synchronized(tasks) { tasks[taskId] } ?: return
        if (task.status != DownloadStatus.COMPLETED) {
            task.status = DownloadStatus.PAUSED
            task.speedBytesPerSec = 0L
            store.upsertTask(task)
            publish()
        }
    }

    /**
     * Immediately stops an active/queued download (cancels all parallel HTTP worker streams)
     * while preserving downloaded bytes on disk in case the user later chooses to resume or delete.
     */
    fun stop(taskId: String) {
        activeJobs.remove(taskId)?.cancel()
        val task = synchronized(tasks) { tasks[taskId] } ?: return
        if (task.status != DownloadStatus.COMPLETED) {
            task.status = DownloadStatus.STOPPED
            task.speedBytesPerSec = 0L
            task.errorMessage = null
            store.upsertTask(task)
            publish()
        }
    }

    fun stopAll() {
        val ids = synchronized(tasks) { tasks.keys.toList() }
        for (id in ids) {
            activeJobs.remove(id)?.cancel()
            synchronized(tasks) { tasks[id] }?.let { t ->
                if (t.status != DownloadStatus.COMPLETED) {
                    t.status = DownloadStatus.STOPPED
                    t.speedBytesPerSec = 0L
                    store.upsertTask(t)
                }
            }
        }
        publish()
    }

    /**
     * Removes a task from the Tessura download list.
     * @param deleteLocalFile `true` = Delete (removes from list AND deletes partial/completed file from phone storage);
     *                        `false` = Remove (removes from list only, keeping the file on phone storage).
     */
    fun removeOrDeleteTask(taskId: String, deleteLocalFile: Boolean) {
        activeJobs.remove(taskId)?.cancel()
        val removed = synchronized(tasks) { tasks.remove(taskId) }
        store.deleteTask(taskId)
        if (deleteLocalFile && removed != null && removed.targetFile.exists()) {
            runCatching { removed.targetFile.delete() }
        }
        publish()
    }

    fun removeOrDeleteTasks(taskIds: Collection<String>, deleteLocalFile: Boolean) {
        for (id in taskIds.toList()) {
            activeJobs.remove(id)?.cancel()
            val removed = synchronized(tasks) { tasks.remove(id) }
            store.deleteTask(id)
            if (deleteLocalFile && removed != null && removed.targetFile.exists()) {
                runCatching { removed.targetFile.delete() }
            }
        }
        publish()
    }

    fun updatePcRuleForTasks(taskIds: Collection<String>, rule: PcPostDownloadRule) {
        synchronized(tasks) {
            for (id in taskIds) {
                tasks[id]?.let { t ->
                    t.pcRule = rule
                    store.upsertTask(t)
                }
            }
        }
        publish()
    }

    private suspend fun runTask(task: DownloadTask) {
        try {
            task.status = DownloadStatus.DOWNLOADING
            task.errorMessage = null
            publish()

            if (task.totalBytes > 0 && (!task.targetFile.exists() || task.targetFile.length() != task.totalBytes)) {
                RandomAccessFile(task.targetFile, "rw").use { raf ->
                    raf.setLength(task.totalBytes)
                }
            }

            val rateLimiter = BandwidthLimiter(task.options.speedLimitBytesPerSec)

            val progressTicker = scope.launch {
                var lastBytes = computeDownloadedBytes(task)
                var lastTime = System.currentTimeMillis()
                while (isActive && task.status == DownloadStatus.DOWNLOADING) {
                    delay(600)
                    val nowBytes = computeDownloadedBytes(task)
                    val nowTime = System.currentTimeMillis()
                    val dtSec = ((nowTime - lastTime).coerceAtLeast(1L)) / 1000.0
                    task.downloadedBytes = nowBytes
                    task.speedBytesPerSec = ((nowBytes - lastBytes) / dtSec).toLong().coerceAtLeast(0L)
                    lastBytes = nowBytes
                    lastTime = nowTime
                    store.upsertTask(task)
                    publish()
                }
            }

            try {
                if (!task.supportsRanges || task.totalBytes <= 0L) {
                    downloadSingleStream(task, rateLimiter)
                } else {
                    downloadMultiSegmented(task, rateLimiter)
                }
            } finally {
                progressTicker.cancel()
            }

            task.downloadedBytes = task.targetFile.length()
            task.speedBytesPerSec = 0L

            val sha = computeFileSha256(task.targetFile)
            task.sha256Hex = sha
            val expected = task.options.expectedChecksumSha256?.trim()?.lowercase()
            if (!expected.isNullOrEmpty() && expected != sha.lowercase()) {
                task.status = DownloadStatus.FAILED
                task.errorMessage = "Checksum mismatch (expected ${expected.take(12)}…, got ${sha.take(12)}…)"
                store.upsertTask(task)
                publish()
                return
            }

            task.status = DownloadStatus.COMPLETED
            store.upsertTask(task)
            publish()

            checkAndTriggerPcGroupSync(task)
        } catch (ce: CancellationException) {
            throw ce
        } catch (le: LinkExpiredException) {
            task.status = DownloadStatus.LINK_EXPIRED
            task.speedBytesPerSec = 0L
            task.errorMessage = le.message ?: "Download link expired (HTTP ${le.httpCode}). Tap 'Refresh Link' to resume."
            store.upsertTask(task)
            publish()
        } catch (e: Exception) {
            task.status = DownloadStatus.FAILED
            task.speedBytesPerSec = 0L
            task.errorMessage = e.message ?: "Download failed"
            store.upsertTask(task)
            publish()
        }
    }

    private suspend fun downloadMultiSegmented(task: DownloadTask, limiter: BandwidthLimiter) = coroutineScope {
        val workerCount = task.options.parallelConnections.coerceIn(1, 16)
        val workers = (0 until workerCount).map {
            async {
                while (isActive) {
                    val seg = claimOrSplitSegment(task) ?: break
                    downloadSegmentWithRetry(task, seg, limiter)
                }
            }
        }
        workers.awaitAll()
    }

    private val claimedSegmentIds = ConcurrentHashMap.newKeySet<Int>()

    /**
     * Claims an unclaimed incomplete segment, OR dynamically splits the largest in-flight segment (>= 2 MB left)
     * in half (IDM-style dynamic segment splitting).
     */
    private fun claimOrSplitSegment(task: DownloadTask): DownloadSegment? {
        synchronized(task.segments) {
            val free = task.segments.firstOrNull { !it.isDone && !claimedSegmentIds.contains(it.id) }
            if (free != null) {
                claimedSegmentIds.add(free.id)
                return free
            }

            if (!task.options.dynamicSegmentSplitting) return null

            val largest = task.segments
                .filter { !it.isDone }
                .maxByOrNull { it.remainingBytes }
                ?: return null

            val minSplitThreshold = 2L * 1024L * 1024L // 2 MB minimum to split
            if (largest.remainingBytes < minSplitThreshold) return null

            val mid = largest.currentOffset + (largest.remainingBytes / 2L)
            val newEndForOriginal = mid - 1L
            val oldEnd = largest.endOffsetInclusive
            largest.endOffsetInclusive = newEndForOriginal

            val nextId = (task.segments.maxOfOrNull { it.id } ?: 0) + 1
            val splitSeg = DownloadSegment(
                id = nextId,
                startOffset = mid,
                currentOffset = mid,
                endOffsetInclusive = oldEnd
            )
            task.segments.add(splitSeg)
            claimedSegmentIds.add(splitSeg.id)
            return splitSeg
        }
    }

    private suspend fun downloadSegmentWithRetry(
        task: DownloadTask,
        seg: DownloadSegment,
        limiter: BandwidthLimiter
    ) {
        var attempt = 0
        try {
            while (!seg.isDone) {
                try {
                    streamRangeIntoFile(task, seg, limiter)
                } catch (ce: CancellationException) {
                    throw ce
                } catch (le: LinkExpiredException) {
                    throw le
                } catch (ioe: IOException) {
                    attempt++
                    if (attempt > task.options.maxRetries) throw ioe
                    val backoff = task.options.baseRetryDelayMs * (1L shl min(attempt - 1, 4))
                    delay(backoff)
                }
            }
        } finally {
            claimedSegmentIds.remove(seg.id)
        }
    }

    private suspend fun streamRangeIntoFile(
        task: DownloadTask,
        seg: DownloadSegment,
        limiter: BandwidthLimiter
    ) {
        val start = seg.currentOffset
        val end = seg.endOffsetInclusive
        if (start > end) return

        val reqBuilder = Request.Builder()
            .url(task.url)
            .header("Range", "bytes=$start-$end")
            .header("User-Agent", task.options.customUserAgent)
        task.options.referer?.let { reqBuilder.header("Referer", it) }
        task.options.cookieHeader?.let { reqBuilder.header("Cookie", it) }

        httpClient.newCall(reqBuilder.build()).execute().use { resp ->
            if (resp.code in listOf(401, 403, 410)) {
                throw LinkExpiredException(resp.code, "Link expired (HTTP ${resp.code}). Paste refreshed URL to resume.")
            }
            if (resp.code != 206 && resp.code != 200) {
                throw IOException("Unexpected HTTP ${resp.code} on range $start-$end")
            }
            val body = resp.body ?: throw IOException("Empty response body")
            RandomAccessFile(task.targetFile, "rw").use { raf ->
                raf.seek(seg.currentOffset)
                val buf = ByteArray(64 * 1024)
                val stream = body.byteStream()
                while (seg.currentOffset <= seg.endOffsetInclusive) {
                    val maxAllowed = (seg.endOffsetInclusive - seg.currentOffset + 1L)
                        .coerceAtMost(buf.size.toLong())
                        .toInt()
                    if (maxAllowed <= 0) break
                    val read = stream.read(buf, 0, maxAllowed)
                    if (read == -1) break
                    limiter.acquire(read)
                    raf.write(buf, 0, read)
                    seg.currentOffset += read
                }
            }
        }
    }

    private suspend fun downloadSingleStream(task: DownloadTask, limiter: BandwidthLimiter) {
        val reqBuilder = Request.Builder()
            .url(task.url)
            .header("User-Agent", task.options.customUserAgent)
        task.options.referer?.let { reqBuilder.header("Referer", it) }
        task.options.cookieHeader?.let { reqBuilder.header("Cookie", it) }

        httpClient.newCall(reqBuilder.build()).execute().use { resp ->
            if (resp.code in listOf(401, 403, 410)) {
                throw LinkExpiredException(resp.code, "Link expired (HTTP ${resp.code}).")
            }
            if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
            val body = resp.body ?: throw IOException("Empty body")
            task.targetFile.outputStream().use { out ->
                val buf = ByteArray(64 * 1024)
                val stream = body.byteStream()
                while (true) {
                    val read = stream.read(buf)
                    if (read == -1) break
                    limiter.acquire(read)
                    out.write(buf, 0, read)
                    task.downloadedBytes += read
                }
            }
        }
    }

    private suspend fun checkAndTriggerPcGroupSync(completedTask: DownloadTask) {
        if (!completedTask.pcRule.selectedForPc || completedTask.pcRule.action == TransferAction.NONE) return
        val groupName = completedTask.partDescriptor?.groupName ?: completedTask.fileName.substringBeforeLast('.')

        val groupSelectedTasks = synchronized(tasks) {
            tasks.values.filter { t ->
                val g = t.partDescriptor?.groupName ?: t.fileName.substringBeforeLast('.')
                g.equals(groupName, ignoreCase = true) && t.pcRule.selectedForPc && t.pcRule.action != TransferAction.NONE
            }
        }

        if (groupSelectedTasks.isNotEmpty() && groupSelectedTasks.all { it.status == DownloadStatus.COMPLETED }) {
            val ordered = groupSelectedTasks.sortedBy { it.partDescriptor?.partNumber ?: 1 }
            onArchiveGroupReadyForPc(groupName, ordered)
        }
    }

    private fun verifyOverlapWindow(
        newUrl: String,
        options: DownloadOptions,
        file: File,
        offset: Long,
        length: Int
    ): Boolean {
        val end = offset + length - 1
        val reqBuilder = Request.Builder()
            .url(newUrl)
            .header("Range", "bytes=$offset-$end")
            .header("User-Agent", options.customUserAgent)
        options.referer?.let { reqBuilder.header("Referer", it) }
        options.cookieHeader?.let { reqBuilder.header("Cookie", it) }

        httpClient.newCall(reqBuilder.build()).execute().use { resp ->
            if (resp.code != 206) return false
            val remoteBytes = resp.body?.bytes() ?: return false
            if (remoteBytes.size != length) return false
            val localBytes = ByteArray(length)
            RandomAccessFile(file, "r").use { raf ->
                raf.seek(offset)
                raf.readFully(localBytes)
            }
            return remoteBytes.contentEquals(localBytes)
        }
    }

    private fun probeRemoteFile(url: String, options: DownloadOptions): RemoteProbeResult {
        val reqBuilder = Request.Builder()
            .url(url)
            .header("Range", "bytes=0-0")
            .header("User-Agent", options.customUserAgent)
        options.referer?.let { reqBuilder.header("Referer", it) }
        options.cookieHeader?.let { reqBuilder.header("Cookie", it) }

        httpClient.newCall(reqBuilder.build()).execute().use { resp ->
            if (!resp.isSuccessful && resp.code != 206) {
                throw IOException("Probe failed with HTTP ${resp.code}")
            }
            val contentRange = resp.header("Content-Range") // e.g. "bytes 0-0/1073741824"
            val totalFromRange = contentRange?.substringAfterLast('/')?.toLongOrNull()
            val totalLen = totalFromRange ?: resp.header("Content-Length")?.toLongOrNull() ?: -1L
            val acceptsRanges = resp.code == 206 || resp.header("Accept-Ranges")?.equals("bytes", true) == true
            val fileName = extractFileName(resp.header("Content-Disposition"), resp.request.url.encodedPath)
            return RemoteProbeResult(
                fileName = fileName,
                contentLength = totalLen,
                acceptsRanges = acceptsRanges && totalLen > 0,
                etag = resp.header("ETag"),
                lastModified = resp.header("Last-Modified")
            )
        }
    }

    private fun buildInitialSegments(
        totalBytes: Long,
        supportsRanges: Boolean,
        parallelConnections: Int
    ): List<DownloadSegment> {
        if (!supportsRanges || totalBytes <= 0L) {
            return listOf(DownloadSegment(0, 0L, 0L, (totalBytes - 1L).coerceAtLeast(0L)))
        }
        val count = parallelConnections.coerceIn(1, 16)
        val chunk = totalBytes / count
        if (chunk < 256 * 1024) {
            return listOf(DownloadSegment(0, 0L, 0L, totalBytes - 1L))
        }
        return (0 until count).map { idx ->
            val start = idx * chunk
            val end = if (idx == count - 1) totalBytes - 1L else ((idx + 1) * chunk - 1L)
            DownloadSegment(idx, start, start, end)
        }
    }

    private fun computeDownloadedBytes(task: DownloadTask): Long =
        synchronized(task.segments) {
            if (task.segments.isEmpty()) task.downloadedBytes
            else task.segments.sumOf { it.completedBytes }
        }

    private fun publish() {
        onTasksUpdated(snapshotTasks())
    }

    companion object {
        fun computeFileSha256(file: File): String {
            val md = MessageDigest.getInstance("SHA-256")
            file.inputStream().buffered(256 * 1024).use { ins ->
                val buf = ByteArray(256 * 1024)
                while (true) {
                    val r = ins.read(buf)
                    if (r <= 0) break
                    md.update(buf, 0, r)
                }
            }
            return md.digest().joinToString("") { "%02x".format(it) }
        }

        private fun extractFileName(contentDisposition: String?, urlPath: String): String {
            if (!contentDisposition.isNullOrBlank()) {
                val utf8Match = Regex("""filename\*=UTF-8''([^;\r\n]+)""", RegexOption.IGNORE_CASE)
                    .find(contentDisposition)
                if (utf8Match != null) {
                    return URLDecoder.decode(utf8Match.groupValues[1], "UTF-8")
                }
                val stdMatch = Regex("""filename="?([^";\r\n]+)"?""", RegexOption.IGNORE_CASE)
                    .find(contentDisposition)
                if (stdMatch != null) {
                    return stdMatch.groupValues[1].trim()
                }
            }
            val seg = urlPath.substringAfterLast('/').takeIf { it.isNotBlank() } ?: "download.bin"
            return URLDecoder.decode(seg, "UTF-8")
        }
    }
}

private data class RemoteProbeResult(
    val fileName: String,
    val contentLength: Long,
    val acceptsRanges: Boolean,
    val etag: String?,
    val lastModified: String?
)

private class LinkExpiredException(val httpCode: Int, message: String) : IOException(message)

private class BandwidthLimiter(private val bytesPerSec: Long) {
    private var nextAllowedNano = System.nanoTime()

    suspend fun acquire(bytes: Int) {
        if (bytesPerSec <= 0L || bytes <= 0) return
        val waitMs: Long
        synchronized(this) {
            val now = System.nanoTime()
            val durationNano = (bytes.toDouble() / bytesPerSec.toDouble() * 1_000_000_000.0).toLong()
            val target = maxOf(now, nextAllowedNano)
            nextAllowedNano = target + durationNano
            waitMs = ((target - now) / 1_000_000L).coerceAtLeast(0L)
        }
        if (waitMs > 2L) {
            delay(waitMs)
        }
    }
}
