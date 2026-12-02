package com.tessura.mobile.ui

import android.app.Application
import android.os.Environment
import android.provider.Settings
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.tessura.mobile.engine.DownloadOptions
import com.tessura.mobile.engine.DownloadStateStore
import com.tessura.mobile.engine.DownloadStatus
import com.tessura.mobile.engine.DownloadTask
import com.tessura.mobile.engine.PcPostDownloadRule
import com.tessura.mobile.engine.SegmentedDownloadEngine
import com.tessura.mobile.engine.TransferAction
import com.tessura.mobile.engine.TransportMode
import com.tessura.mobile.service.OvernightKeepAliveService
import com.tessura.mobile.transfer.BatchSyncOutcome
import com.tessura.mobile.transfer.EstimatedSpeedMeasurement
import com.tessura.mobile.transfer.PcPairingConfig
import com.tessura.mobile.transfer.PcTransferClient
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.io.File

data class TessuraMobileUiState(
    val tasks: List<DownloadTask> = emptyList(),
    val selectedTaskIds: Set<String> = emptySet(),
    val transportMode: TransportMode = TransportMode.USB,
    val usbDebuggingEnabledOnPhone: Boolean = false,
    val pcConfig: PcPairingConfig = PcPairingConfig(host = "127.0.0.1", transport = TransportMode.USB),
    val pcConnectedName: String? = null,
    // Estimated speed stays strictly null / hidden unless user explicitly taps Check Estimated Speed / Test USB Send Speed!
    val lanSpeedMeasurement: EstimatedSpeedMeasurement? = null,
    val usbSpeedMeasurement: EstimatedSpeedMeasurement? = null,
    val speedTestRunning: Boolean = false,
    val transferAction: TransferAction = TransferAction.CUT_TO_PC,
    val autoExtractOnPc: Boolean = true,
    val archivePassword: String = "",
    val pcTransferActive: Boolean = false,
    val activeBatchOutcome: BatchSyncOutcome? = null,
    val statusBanner: String = "Ready"
)

class TessuraViewModel(app: Application) : AndroidViewModel(app) {
    private val store = DownloadStateStore(app)
    private val pcClient = PcTransferClient()
    private var activePcTransferJob: Job? = null
    private val downloadDir = File(
        app.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: app.filesDir,
        "TessuraParts"
    )

    private val _uiState = MutableStateFlow(
        TessuraMobileUiState(
            usbDebuggingEnabledOnPhone = isAdbEnabled(app)
        )
    )
    val uiState: StateFlow<TessuraMobileUiState> = _uiState.asStateFlow()

    private val engine = SegmentedDownloadEngine(
        downloadDir = downloadDir,
        store = store,
        onTasksUpdated = { updated ->
            val anyDownloading = updated.any {
                it.status == DownloadStatus.DOWNLOADING || it.status == DownloadStatus.PROBING || it.status == DownloadStatus.QUEUED
            }
            if (anyDownloading) {
                OvernightKeepAliveService.start(app, "Downloading archive in background…")
            } else if (!_uiState.value.pcTransferActive) {
                OvernightKeepAliveService.stop(app)
            }
            _uiState.update { state ->
                val validIds = updated.map { it.taskId }.toSet()
                val prunedSelected = state.selectedTaskIds.intersect(validIds)
                val nextSelected = if (prunedSelected.isEmpty() && state.tasks.isEmpty()) {
                    updated.filter { it.pcRule.selectedForPc }.map { it.taskId }.toSet()
                } else {
                    prunedSelected
                }
                state.copy(tasks = updated, selectedTaskIds = nextSelected)
            }
        },
        onArchiveGroupReadyForPc = { groupName, readyParts ->
            val current = _uiState.value
            val pw = readyParts.firstOrNull()?.pcRule?.archivePassword
                ?: current.archivePassword.takeIf { it.isNotBlank() }
            val action = readyParts.firstOrNull()?.pcRule?.action ?: current.transferAction
            val autoExt = readyParts.firstOrNull()?.pcRule?.autoExtractOnPc ?: current.autoExtractOnPc

            OvernightKeepAliveService.start(app, "Sending '$groupName' to PC & extracting…")
            _uiState.update { it.copy(statusBanner = "All selected parts of '$groupName' downloaded. Sending to PC…") }
            val res = pcClient.transferBatchToPc(
                config = current.pcConfig,
                groupName = groupName,
                parts = readyParts,
                action = action,
                autoExtract = autoExt,
                archivePassword = pw
            )
            res.onSuccess { outcome ->
                val msg = when (outcome.status) {
                    "EXTRACTED" -> "Completed: '$groupName' verified & extracted on PC."
                    "CORRUPT_PARTS" -> "Checksum error on PC in: ${outcome.corruptParts.joinToString(", ")}. Tap 'Resend Corrupt Part' to delete on PC & resend."
                    "PASSWORD_REQUIRED", "WRONG_PASSWORD" -> "Archive '$groupName' needs a password to extract."
                    else -> "Batch status: ${outcome.status}"
                }
                _uiState.update { it.copy(activeBatchOutcome = outcome, statusBanner = msg, tasks = store.loadAllTasks()) }
            }.onFailure { err ->
                _uiState.update { it.copy(statusBanner = "PC transfer waiting: ${err.message}") }
            }
            val stillBusy = store.loadAllTasks().any { it.status == DownloadStatus.DOWNLOADING }
            if (!stillBusy) {
                OvernightKeepAliveService.stop(app)
            }
        }
    )

    init {
        _uiState.update { it.copy(tasks = engine.snapshotTasks()) }
    }

    private fun isAdbEnabled(app: Application): Boolean =
        runCatching {
            Settings.Global.getInt(app.contentResolver, Settings.Global.ADB_ENABLED, 0) == 1
        }.getOrDefault(false)

    fun refreshUsbDebuggingCheck() {
        val enabled = isAdbEnabled(getApplication())
        _uiState.update {
            it.copy(
                usbDebuggingEnabledOnPhone = enabled,
                statusBanner = if (enabled) {
                    "USB Debugging is enabled. Connect cable to PC."
                } else {
                    "Enable 'USB Debugging' in Android Developer Options to transfer via USB cable."
                }
            )
        }
    }

    fun selectTransport(mode: TransportMode) {
        val enabled = isAdbEnabled(getApplication())
        _uiState.update { st ->
            val updatedCfg = if (mode == TransportMode.USB) {
                st.pcConfig.copy(host = "127.0.0.1", transport = TransportMode.USB)
            } else {
                st.pcConfig.copy(transport = TransportMode.LAN)
            }
            st.copy(
                transportMode = mode,
                usbDebuggingEnabledOnPhone = enabled,
                pcConfig = updatedCfg
            )
        }
    }

    fun applyScannedLanQr(rawJson: String) {
        runCatching { PcPairingConfig.fromQrJson(rawJson) }
            .onSuccess { cfg ->
                _uiState.update {
                    it.copy(
                        transportMode = TransportMode.LAN,
                        pcConfig = cfg,
                        pcConnectedName = cfg.pcName,
                        lanSpeedMeasurement = null, // Do NOT show speed until user explicitly clicks Check Estimated Speed!
                        statusBanner = "Paired with ${cfg.pcName} (${cfg.host}:${cfg.port}) over Local Network."
                    )
                }
            }
            .onFailure { err ->
                _uiState.update { it.copy(statusBanner = "Invalid QR payload: ${err.message}") }
            }
    }

    fun updateManualUsbOrLanToken(host: String, port: Int, token: String) {
        _uiState.update { st ->
            st.copy(
                pcConfig = st.pcConfig.copy(
                    host = if (st.transportMode == TransportMode.USB) "127.0.0.1" else host,
                    port = port,
                    token = token
                )
            )
        }
    }

    /**
     * Explicit user-initiated LAN speed check ("Check Estimated Speed" — shown ONLY when requested).
     */
    fun checkEstimatedLanSpeed() {
        viewModelScope.launch {
            _uiState.update { it.copy(speedTestRunning = true, statusBanner = "Checking estimated Local Network speed…") }
            val cfg = _uiState.value.pcConfig.copy(transport = TransportMode.LAN)
            pcClient.measureSendSpeed(cfg, probeMegabytes = 16)
                .onSuccess { m ->
                    _uiState.update {
                        it.copy(
                            speedTestRunning = false,
                            lanSpeedMeasurement = m,
                            statusBanner = "LAN Estimated Speed: %.2f MB/s (%.1f Mbps)".format(m.megabytesPerSec, m.megabitsPerSec)
                        )
                    }
                }
                .onFailure { err ->
                    _uiState.update {
                        it.copy(speedTestRunning = false, statusBanner = "LAN speed check failed: ${err.message}")
                    }
                }
        }
    }

    /**
     * Explicit user-initiated USB cable send speed test ("Test USB Send Speed").
     */
    fun testUsbSendSpeed() {
        refreshUsbDebuggingCheck()
        if (!_uiState.value.usbDebuggingEnabledOnPhone) {
            _uiState.update {
                it.copy(statusBanner = "Please enable 'USB Debugging' in Developer Options before testing USB send speed.")
            }
            return
        }
        viewModelScope.launch {
            _uiState.update { it.copy(speedTestRunning = true, statusBanner = "Testing USB cable send speed…") }
            val cfg = _uiState.value.pcConfig.copy(host = "127.0.0.1", transport = TransportMode.USB)
            pcClient.measureSendSpeed(cfg, probeMegabytes = 24)
                .onSuccess { m ->
                    _uiState.update {
                        it.copy(
                            speedTestRunning = false,
                            usbSpeedMeasurement = m,
                            statusBanner = "USB Send Speed: %.2f MB/s (%.1f Mbps)".format(m.megabytesPerSec, m.megabitsPerSec)
                        )
                    }
                }
                .onFailure { err ->
                    _uiState.update {
                        it.copy(speedTestRunning = false, statusBanner = "USB speed test error: ${err.message}")
                    }
                }
        }
    }

    fun addDownload(
        urlsBlock: String,
        parallelConnections: Int,
        speedLimitKbPerSec: Long,
        referer: String,
        cookie: String,
        expectedSha256: String
    ) {
        val urls = urlsBlock.lines().map { it.trim() }.filter { it.startsWith("http://") || it.startsWith("https://") }
        if (urls.isEmpty()) return

        val st = _uiState.value
        val options = DownloadOptions(
            parallelConnections = parallelConnections.coerceIn(1, 16),
            dynamicSegmentSplitting = true,
            speedLimitBytesPerSec = (speedLimitKbPerSec.coerceAtLeast(0L)) * 1024L,
            referer = referer.trim().ifEmpty { null },
            cookieHeader = cookie.trim().ifEmpty { null },
            expectedChecksumSha256 = expectedSha256.trim().ifEmpty { null }
        )
        val rule = PcPostDownloadRule(
            selectedForPc = true,
            action = st.transferAction,
            autoExtractOnPc = st.autoExtractOnPc,
            archivePassword = st.archivePassword.ifBlank { null }
        )

        for (u in urls) {
            engine.enqueueUrl(url = u, options = options, pcRule = rule)
        }
        _uiState.update { it.copy(statusBanner = "Queued ${urls.size} part download(s).") }
    }

    fun refreshExpiredLink(taskId: String, newUrl: String) {
        engine.refreshDownloadLinkAndResume(taskId, newUrl) { errMsg ->
            _uiState.update { it.copy(statusBanner = errMsg) }
        }
    }

    fun pauseOrResume(task: DownloadTask) {
        if (task.status == DownloadStatus.DOWNLOADING || task.status == DownloadStatus.PROBING || task.status == DownloadStatus.QUEUED) {
            engine.pause(task.taskId)
        } else {
            engine.startOrResume(task.taskId)
        }
    }

    fun stopTask(taskId: String) {
        engine.stop(taskId)
        _uiState.update { it.copy(statusBanner = "Stopped download.") }
    }

    fun stopAllDownloadsAndTransfers() {
        engine.stopAll()
        activePcTransferJob?.cancel()
        activePcTransferJob = null
        OvernightKeepAliveService.stop(getApplication())
        _uiState.update { it.copy(pcTransferActive = false, statusBanner = "Stopped all active downloads & PC transfers.") }
    }

    /**
     * Remove from list only (`deleteFile = false`) OR Delete from list + phone disk (`deleteFile = true`).
     */
    fun removeOrDeleteTask(taskId: String, deleteFile: Boolean) {
        engine.removeOrDeleteTask(taskId, deleteLocalFile = deleteFile)
        _uiState.update { st ->
            st.copy(
                selectedTaskIds = st.selectedTaskIds - taskId,
                statusBanner = if (deleteFile) "Deleted task & local file from phone." else "Removed task from list."
            )
        }
    }

    fun removeOrDeleteSelected(deleteFiles: Boolean) {
        val ids = _uiState.value.selectedTaskIds
        if (ids.isEmpty()) {
            _uiState.update { it.copy(statusBanner = "No items selected.") }
            return
        }
        engine.removeOrDeleteTasks(ids, deleteLocalFile = deleteFiles)
        _uiState.update { st ->
            st.copy(
                selectedTaskIds = emptySet(),
                statusBanner = if (deleteFiles) {
                    "Deleted ${ids.size} selected item(s) and their files from phone."
                } else {
                    "Removed ${ids.size} selected item(s) from list."
                }
            )
        }
    }

    fun togglePartSelection(taskId: String) {
        _uiState.update { st ->
            val next = st.selectedTaskIds.toMutableSet()
            if (!next.add(taskId)) next.remove(taskId)
            st.copy(selectedTaskIds = next)
        }
    }

    fun updatePcSyncOptions(action: TransferAction, autoExtract: Boolean, password: String) {
        _uiState.update {
            it.copy(transferAction = action, autoExtractOnPc = autoExtract, archivePassword = password)
        }
        val rule = PcPostDownloadRule(
            selectedForPc = true,
            action = action,
            autoExtractOnPc = autoExtract,
            archivePassword = password.ifBlank { null }
        )
        engine.updatePcRuleForTasks(_uiState.value.selectedTaskIds, rule)
    }

    fun sendSelectedPartsNow() {
        val st = _uiState.value
        val selected = st.tasks.filter { st.selectedTaskIds.contains(it.taskId) && it.targetFile.exists() }
        if (selected.isEmpty()) {
            _uiState.update { it.copy(statusBanner = "Select at least one completed archive part to send to PC.") }
            return
        }
        val groupName = selected.first().partDescriptor?.groupName ?: selected.first().fileName.substringBeforeLast('.')

        activePcTransferJob?.cancel()
        activePcTransferJob = viewModelScope.launch {
            OvernightKeepAliveService.start(getApplication(), "Sending '$groupName' to PC…")
            _uiState.update {
                it.copy(
                    pcTransferActive = true,
                    statusBanner = "Sending ${selected.size} selected part(s) of '$groupName' to PC…"
                )
            }
            try {
                pcClient.transferBatchToPc(
                    config = st.pcConfig,
                    groupName = groupName,
                    parts = selected.sortedBy { it.partDescriptor?.partNumber ?: 1 },
                    action = st.transferAction,
                    autoExtract = st.autoExtractOnPc,
                    archivePassword = st.archivePassword.ifBlank { null }
                ).onSuccess { outcome ->
                    val banner = if (outcome.corruptParts.isNotEmpty()) {
                        "Checksum error on PC in ${outcome.corruptParts.joinToString(", ")}. Tap 'Delete on PC & Resend Broken Part'."
                    } else {
                        "PC Status: ${outcome.status}"
                    }
                    _uiState.update { it.copy(activeBatchOutcome = outcome, statusBanner = banner) }
                }.onFailure { err ->
                    _uiState.update { it.copy(statusBanner = "Send error: ${err.message}") }
                }
            } finally {
                _uiState.update { it.copy(pcTransferActive = false) }
                val stillDownloading = engine.snapshotTasks().any { it.status == DownloadStatus.DOWNLOADING }
                if (!stillDownloading) {
                    OvernightKeepAliveService.stop(getApplication())
                }
            }
        }
    }

    /**
     * One-tap Corrupt Volume Recovery: deletes the broken volume (e.g. `eldenringpart05.rar`) on PC,
     * resends ONLY that volume from Mobile, and automatically re-extracts on PC.
     */
    fun resendCorruptPartsAndReExtract() {
        val st = _uiState.value
        val outcome = st.activeBatchOutcome ?: return
        if (outcome.corruptParts.isEmpty()) return

        val corruptSet = outcome.corruptParts.map { it.lowercase() }.toSet()
        val corruptTasks = st.tasks.filter { corruptSet.contains(it.fileName.lowercase()) }
        val batchTasks = st.tasks.filter { st.selectedTaskIds.contains(it.taskId) }

        viewModelScope.launch {
            _uiState.update {
                it.copy(statusBanner = "Deleting ${outcome.corruptParts.joinToString(", ")} on PC & resending clean copy…")
            }
            pcClient.deleteCorruptOnPcResendAndExtract(
                config = st.pcConfig,
                batchId = outcome.batchId,
                corruptTasks = corruptTasks,
                allBatchTasks = batchTasks,
                action = st.transferAction,
                passwordOverride = st.archivePassword.ifBlank { null }
            ).onSuccess { nextOutcome ->
                val msg = if (nextOutcome.status == "EXTRACTED") {
                    "Recovered & extracted cleanly on PC!"
                } else {
                    "Status after resend: ${nextOutcome.status} (${nextOutcome.errorDetail})"
                }
                _uiState.update { it.copy(activeBatchOutcome = nextOutcome, statusBanner = msg) }
            }.onFailure { err ->
                _uiState.update { it.copy(statusBanner = "Resend failed: ${err.message}") }
            }
        }
    }
}
