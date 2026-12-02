package com.tessura.mobile.engine

import java.io.File

enum class DownloadStatus {
    QUEUED,
    PROBING,
    DOWNLOADING,
    PAUSED,
    STOPPED,
    LINK_EXPIRED,
    COMPLETED,
    FAILED
}

enum class TransferAction {
    NONE,
    COPY_TO_PC,
    CUT_TO_PC
}

enum class TransportMode {
    USB,
    LAN
}

/**
 * Byte-range segment state persisted for instant resume & dynamic segment splitting.
 */
data class DownloadSegment(
    val id: Int,
    val startOffset: Long,
    @Volatile var currentOffset: Long,
    @Volatile var endOffsetInclusive: Long
) {
    val remainingBytes: Long
        get() = (endOffsetInclusive - currentOffset + 1L).coerceAtLeast(0L)

    val completedBytes: Long
        get() = (currentOffset - startOffset).coerceAtLeast(0L)

    val isDone: Boolean
        get() = currentOffset > endOffsetInclusive
}

/**
 * Download engine options (ADM / IDM core mechanics — clean Tessura terminology).
 */
data class DownloadOptions(
    val parallelConnections: Int = 8,         // 1..16 concurrent byte-range streams
    val dynamicSegmentSplitting: Boolean = true,
    val speedLimitBytesPerSec: Long = 0L,     // 0 = unlimited
    val maxRetries: Int = 8,
    val baseRetryDelayMs: Long = 1500L,
    val customUserAgent: String = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36",
    val referer: String? = null,
    val cookieHeader: String? = null,
    val expectedChecksumSha256: String? = null,
    val wifiOnly: Boolean = false
)

/**
 * Post-completion PC Automation Policy attached to an archive group or selected set of parts.
 *
 * Example: User downloads `robloxpart01..03`, selects the parts, sets `CUT_TO_PC` + `autoExtractOnPc = true`
 * + optional `archivePassword`. As soon as all selected parts finish downloading, Tessura automatically
 * streams them to PC, verifies SHA-256 + extracts with the password, and (for CUT) deletes the mobile
 * copies ONLY after PC reports `can_delete_mobile_source == true`.
 */
data class PcPostDownloadRule(
    val selectedForPc: Boolean = true,
    val action: TransferAction = TransferAction.CUT_TO_PC,
    val autoExtractOnPc: Boolean = true,
    val archivePassword: String? = null
)

data class DownloadTask(
    val taskId: String,
    @Volatile var url: String,
    val fileName: String,
    val targetFile: File,
    val totalBytes: Long,
    val supportsRanges: Boolean,
    val etag: String?,
    val lastModified: String?,
    val partDescriptor: ArchivePartDescriptor?,
    val options: DownloadOptions,
    @Volatile var status: DownloadStatus = DownloadStatus.QUEUED,
    @Volatile var downloadedBytes: Long = 0L,
    @Volatile var speedBytesPerSec: Long = 0L,
    @Volatile var sha256Hex: String? = null,
    @Volatile var errorMessage: String? = null,
    val segments: MutableList<DownloadSegment> = mutableListOf(),
    @Volatile var pcRule: PcPostDownloadRule = PcPostDownloadRule(),
    @Volatile var pcSyncStatus: String = "Idle" // "Idle" | "Sending" | "Verified" | "Corrupt - Resend Ready" | "Extracted"
)
