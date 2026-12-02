package com.tessura.mobile.ui

import android.Manifest
import android.content.Intent
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import com.tessura.mobile.engine.DownloadStatus
import com.tessura.mobile.engine.DownloadTask
import com.tessura.mobile.engine.TransferAction
import com.tessura.mobile.engine.TransportMode
import com.tessura.mobile.ui.theme.FlatBlue
import com.tessura.mobile.ui.theme.FlatRed
import com.tessura.mobile.ui.theme.TextSecondary
import com.tessura.mobile.ui.theme.ZincBackground
import com.tessura.mobile.ui.theme.ZincBorder
import com.tessura.mobile.ui.theme.ZincSurface

/**
 * Tessura Android Main UI — Modern, Minimal, Flat Material 3 (Zero Glow, Zero Gradients, Zero Shadow Clutter).
 */
@Composable
fun TessuraMainScreen(
    viewModel: TessuraViewModel,
    initialSharedUrl: String? = null
) {
    val state by viewModel.uiState.collectAsState()
    val context = LocalContext.current

    var activeTab by remember { mutableIntStateOf(0) }
    var showAddDialog by remember { mutableStateOf(!initialSharedUrl.isNullOrBlank()) }
    var refreshLinkTask by remember { mutableStateOf<DownloadTask?>(null) }
    var showQrScanner by remember { mutableStateOf(false) }

    val cameraPermLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) showQrScanner = true
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(ZincBackground)
    ) {
        // Flat Top Header
        Surface(
            color = ZincSurface,
            border = BorderStroke(1.dp, ZincBorder),
            tonalElevation = 0.dp,
            shadowElevation = 0.dp
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 14.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column {
                    Text(
                        text = "Tessura",
                        style = MaterialTheme.typography.titleLarge,
                        fontWeight = FontWeight.Bold
                    )
                    Text(
                        text = state.statusBanner,
                        style = MaterialTheme.typography.bodySmall,
                        color = TextSecondary,
                        maxLines = 2
                    )
                }
                FlatPrimaryButton(
                    text = "+ Add URL",
                    onClick = { showAddDialog = true }
                )
            }
        }

        TabRow(
            selectedTabIndex = activeTab,
            containerColor = ZincSurface,
            divider = { HorizontalDivider(color = ZincBorder) }
        ) {
            Tab(
                selected = activeTab == 0,
                onClick = { activeTab = 0 },
                text = { Text("Downloads & Parts (${state.tasks.size})") }
            )
            Tab(
                selected = activeTab == 1,
                onClick = { activeTab = 1 },
                text = { Text("PC Connect & Extract") }
            )
        }

        // Corrupt Volume Repair Banner (appears whenever WinRAR / 7-Zip on PC flags a broken part like eldenringpart05.rar)
        val corruptList = state.activeBatchOutcome?.corruptParts.orEmpty()
        if (corruptList.isNotEmpty()) {
            Surface(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                color = Color(0xFF2A1618),
                border = BorderStroke(1.dp, FlatRed),
                shape = RoundedCornerShape(6.dp),
                tonalElevation = 0.dp,
                shadowElevation = 0.dp
            ) {
                Column(
                    modifier = Modifier.padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Text(
                        text = "Checksum Error on PC: ${corruptList.joinToString(", ")}",
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                        color = Color(0xFFFCA5A5)
                    )
                    Text(
                        text = "Delete the broken part on PC, resend a fresh copy from this phone, and re-extract automatically.",
                        style = MaterialTheme.typography.bodySmall,
                        color = Color(0xFFFECACA)
                    )
                    Button(
                        onClick = { viewModel.resendCorruptPartsAndReExtract() },
                        shape = RoundedCornerShape(6.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = FlatRed),
                        elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                    ) {
                        Text("Delete on PC, Resend Part & Extract Again")
                    }
                }
            }
        }

        if (activeTab == 0) {
            DownloadsAndPartsTab(
                state = state,
                onToggleSelect = viewModel::togglePartSelection,
                onPauseOrResume = viewModel::pauseOrResume,
                onStopTask = viewModel::stopTask,
                onStopAll = viewModel::stopAllDownloadsAndTransfers,
                onRemoveOrDeleteTask = viewModel::removeOrDeleteTask,
                onRemoveOrDeleteSelected = viewModel::removeOrDeleteSelected,
                onRefreshLink = { refreshLinkTask = it },
                onSendSelectedNow = viewModel::sendSelectedPartsNow
            )
        } else {
            PcConnectAndExtractTab(
                state = state,
                onSelectTransport = viewModel::selectTransport,
                onOpenDeveloperOptions = {
                    runCatching {
                        context.startActivity(Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS))
                    }
                },
                onScanLanQr = { cameraPermLauncher.launch(Manifest.permission.CAMERA) },
                onCheckLanSpeed = viewModel::checkEstimatedLanSpeed,
                onTestUsbSpeed = viewModel::testUsbSendSpeed,
                onUpdateSyncOptions = viewModel::updatePcSyncOptions,
                onSendSelectedNow = viewModel::sendSelectedPartsNow
            )
        }
    }

    if (showAddDialog) {
        AddSegmentedDownloadDialog(
            initialUrl = initialSharedUrl ?: "",
            onDismiss = { showAddDialog = false },
            onConfirm = { urls, conns, limitKb, referer, cookie, sha ->
                viewModel.addDownload(urls, conns, limitKb, referer, cookie, sha)
                showAddDialog = false
            }
        )
    }

    refreshLinkTask?.let { task ->
        RefreshExpiredLinkDialog(
            task = task,
            onDismiss = { refreshLinkTask = null },
            onConfirmNewUrl = { newUrl ->
                viewModel.refreshExpiredLink(task.taskId, newUrl)
                refreshLinkTask = null
            }
        )
    }

    if (showQrScanner) {
        QrScannerDialog(
            onQrScanned = { raw ->
                showQrScanner = false
                viewModel.applyScannedLanQr(raw)
            },
            onDismiss = { showQrScanner = false }
        )
    }
}

@Composable
private fun DownloadsAndPartsTab(
    state: TessuraMobileUiState,
    onToggleSelect: (String) -> Unit,
    onPauseOrResume: (DownloadTask) -> Unit,
    onStopTask: (String) -> Unit,
    onStopAll: () -> Unit,
    onRemoveOrDeleteTask: (taskId: String, deleteFile: Boolean) -> Unit,
    onRemoveOrDeleteSelected: (deleteFiles: Boolean) -> Unit,
    onRefreshLink: (DownloadTask) -> Unit,
    onSendSelectedNow: () -> Unit
) {
    var confirmDeleteTask by remember { mutableStateOf<DownloadTask?>(null) }
    var confirmBatchDelete by remember { mutableStateOf(false) }

    Column(modifier = Modifier.fillMaxSize()) {
        if (state.tasks.isNotEmpty()) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = "${state.selectedTaskIds.size} selected (${
                            if (state.transferAction == TransferAction.CUT_TO_PC) "Cut + Extract" else "Copy + Extract"
                        })",
                        style = MaterialTheme.typography.bodySmall,
                        color = TextSecondary
                    )
                    FlatPrimaryButton(
                        text = "Send Selected to PC",
                        onClick = onSendSelectedNow
                    )
                }

                // Batch Action Bar: Stop All / Remove Selected / Delete Selected (+ files)
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    OutlinedButton(
                        onClick = onStopAll,
                        shape = RoundedCornerShape(6.dp),
                        border = BorderStroke(1.dp, ZincBorder),
                        elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                    ) {
                        Text("Stop All")
                    }
                    OutlinedButton(
                        onClick = { onRemoveOrDeleteSelected(false) },
                        enabled = state.selectedTaskIds.isNotEmpty(),
                        shape = RoundedCornerShape(6.dp),
                        border = BorderStroke(1.dp, ZincBorder),
                        elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                    ) {
                        Text("Remove")
                    }
                    OutlinedButton(
                        onClick = { confirmBatchDelete = true },
                        enabled = state.selectedTaskIds.isNotEmpty(),
                        shape = RoundedCornerShape(6.dp),
                        border = BorderStroke(1.dp, FlatRed),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = Color(0xFFFCA5A5)),
                        elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                    ) {
                        Text("Delete Files")
                    }
                }
            }
        }

        LazyColumn(
            modifier = Modifier
                .fillMaxSize()
                .padding(horizontal = 14.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            items(state.tasks, key = { it.taskId }) { task ->
                val progress = if (task.totalBytes > 0) {
                    (task.downloadedBytes.toFloat() / task.totalBytes.toFloat()).coerceIn(0f, 1f)
                } else 0f

                FlatCard {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Checkbox(
                            checked = state.selectedTaskIds.contains(task.taskId),
                            onCheckedChange = { onToggleSelect(task.taskId) }
                        )
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = task.fileName,
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = FontWeight.SemiBold
                            )
                            val groupBadge = task.partDescriptor?.let {
                                "Group: ${it.groupName} • Part #${it.partNumber} (${it.format.uppercase()})"
                            } ?: "Single file"
                            Text(
                                text = "$groupBadge • PC: ${task.pcSyncStatus}",
                                style = MaterialTheme.typography.bodySmall,
                                color = TextSecondary
                            )
                        }
                    }

                    Spacer(modifier = Modifier.height(6.dp))
                    LinearProgressIndicator(
                        progress = { progress },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(6.dp),
                        color = FlatBlue,
                        trackColor = ZincBorder
                    )
                    Spacer(modifier = Modifier.height(6.dp))

                    Text(
                        text = "${formatBytes(task.downloadedBytes)} / ${formatBytes(task.totalBytes)} • ${task.status.name}" +
                            if (task.speedBytesPerSec > 0) " • ${formatBytes(task.speedBytesPerSec)}/s" else "",
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = FontFamily.Monospace,
                        color = TextSecondary
                    )

                    Spacer(modifier = Modifier.height(8.dp))

                    // Per-item controls: Pause/Resume, Stop, Update Link, Remove / Delete
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            if (task.status != DownloadStatus.COMPLETED) {
                                OutlinedButton(
                                    onClick = { onPauseOrResume(task) },
                                    shape = RoundedCornerShape(6.dp),
                                    border = BorderStroke(1.dp, ZincBorder),
                                    elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                                ) {
                                    Text(if (task.status == DownloadStatus.DOWNLOADING) "Pause" else "Resume")
                                }
                                if (task.status == DownloadStatus.DOWNLOADING || task.status == DownloadStatus.QUEUED || task.status == DownloadStatus.PROBING) {
                                    OutlinedButton(
                                        onClick = { onStopTask(task.taskId) },
                                        shape = RoundedCornerShape(6.dp),
                                        border = BorderStroke(1.dp, ZincBorder),
                                        elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                                    ) {
                                        Text("Stop")
                                    }
                                }
                            }
                            TextButton(onClick = { onRefreshLink(task) }) {
                                Text("Update Link")
                            }
                        }

                        TextButton(
                            onClick = { confirmDeleteTask = task },
                            colors = ButtonDefaults.textButtonColors(contentColor = Color(0xFFFCA5A5))
                        ) {
                            Text("Remove / Delete")
                        }
                    }

                    task.errorMessage?.let { err ->
                        Text(
                            text = err,
                            style = MaterialTheme.typography.bodySmall,
                            color = Color(0xFFFCA5A5),
                            modifier = Modifier.padding(top = 4.dp)
                        )
                    }
                }
            }
        }
    }

    confirmDeleteTask?.let { target ->
        RemoveOrDeleteDialog(
            title = target.fileName,
            onDismiss = { confirmDeleteTask = null },
            onRemoveFromListOnly = {
                onRemoveOrDeleteTask(target.taskId, false)
                confirmDeleteTask = null
            },
            onDeleteWithFile = {
                onRemoveOrDeleteTask(target.taskId, true)
                confirmDeleteTask = null
            }
        )
    }

    if (confirmBatchDelete) {
        RemoveOrDeleteDialog(
            title = "${state.selectedTaskIds.size} selected item(s)",
            onDismiss = { confirmBatchDelete = false },
            onRemoveFromListOnly = {
                onRemoveOrDeleteSelected(false)
                confirmBatchDelete = false
            },
            onDeleteWithFile = {
                onRemoveOrDeleteSelected(true)
                confirmBatchDelete = false
            }
        )
    }
}

@Composable
private fun RemoveOrDeleteDialog(
    title: String,
    onDismiss: () -> Unit,
    onRemoveFromListOnly: () -> Unit,
    onDeleteWithFile: () -> Unit
) {
    Dialog(onDismissRequest = onDismiss) {
        Surface(
            shape = RoundedCornerShape(8.dp),
            color = ZincSurface,
            border = BorderStroke(1.dp, ZincBorder),
            tonalElevation = 0.dp,
            shadowElevation = 0.dp
        ) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Text(
                    text = "Remove or Delete?",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold
                )
                Text(
                    text = "Choose how to remove '$title':\n• Remove from List: keeps downloaded file on phone.\n• Delete File too: permanently deletes file from phone storage.",
                    style = MaterialTheme.typography.bodySmall,
                    color = TextSecondary
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End
                ) {
                    TextButton(onClick = onDismiss) { Text("Cancel") }
                    Spacer(modifier = Modifier.width(6.dp))
                    OutlinedButton(
                        onClick = onRemoveFromListOnly,
                        shape = RoundedCornerShape(6.dp),
                        border = BorderStroke(1.dp, ZincBorder),
                        elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                    ) {
                        Text("Remove Only")
                    }
                    Spacer(modifier = Modifier.width(6.dp))
                    Button(
                        onClick = onDeleteWithFile,
                        shape = RoundedCornerShape(6.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = FlatRed, contentColor = Color.White),
                        elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                    ) {
                        Text("Delete File")
                    }
                }
            }
        }
    }
}

@Composable
private fun PcConnectAndExtractTab(
    state: TessuraMobileUiState,
    onSelectTransport: (TransportMode) -> Unit,
    onOpenDeveloperOptions: () -> Unit,
    onScanLanQr: () -> Unit,
    onCheckLanSpeed: () -> Unit,
    onTestUsbSpeed: () -> Unit,
    onUpdateSyncOptions: (TransferAction, Boolean, String) -> Unit,
    onSendSelectedNow: () -> Unit
) {
    val selectedTotalBytes = state.tasks
        .filter { state.selectedTaskIds.contains(it.taskId) }
        .sumOf { it.totalBytes.coerceAtLeast(0L) }

    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        // 1. Transport Mode: USB Cable vs Local Network (QR Connect)
        item {
            FlatCard {
                Text(
                    text = "Connection Method",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold
                )
                Spacer(modifier = Modifier.height(8.dp))

                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    TransportChip(
                        label = "USB Cable",
                        selected = state.transportMode == TransportMode.USB,
                        onClick = { onSelectTransport(TransportMode.USB) },
                        modifier = Modifier.weight(1f)
                    )
                    TransportChip(
                        label = "Local Network (Wi-Fi)",
                        selected = state.transportMode == TransportMode.LAN,
                        onClick = { onSelectTransport(TransportMode.LAN) },
                        modifier = Modifier.weight(1f)
                    )
                }

                Spacer(modifier = Modifier.height(12.dp))

                if (state.transportMode == TransportMode.USB) {
                    // USB Cable guidance + USB Debugging check + On-demand Test USB Send Speed
                    Text(
                        text = if (state.usbDebuggingEnabledOnPhone) {
                            "USB Debugging is enabled on this phone. Connect USB cable to PC and click 'Check USB & Enable Tunnel' on Tessura PC."
                        } else {
                            "USB Cable transfer requires 'USB Debugging' enabled in Developer Options."
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = TextSecondary
                    )
                    Spacer(modifier = Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (!state.usbDebuggingEnabledOnPhone) {
                            OutlinedButton(
                                onClick = onOpenDeveloperOptions,
                                shape = RoundedCornerShape(6.dp),
                                border = BorderStroke(1.dp, ZincBorder),
                                elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                            ) {
                                Text("Enable USB Debugging")
                            }
                        }
                        FlatPrimaryButton(
                            text = if (state.speedTestRunning) "Testing…" else "Test USB Send Speed",
                            onClick = onTestUsbSpeed
                        )
                    }

                    // Shown ONLY after user explicitly taps "Test USB Send Speed"
                    state.usbSpeedMeasurement?.let { m ->
                        Spacer(modifier = Modifier.height(8.dp))
                        val etaText = if (selectedTotalBytes > 0) {
                            " • Est. selected parts ETA: ${m.estimateEtaSeconds(selectedTotalBytes)}s"
                        } else ""
                        Text(
                            text = "Estimated USB Send Speed: %.2f MB/s (%.1f Mbps)%s".format(
                                m.megabytesPerSec,
                                m.megabitsPerSec,
                                etaText
                            ),
                            style = MaterialTheme.typography.bodySmall,
                            fontFamily = FontFamily.Monospace
                        )
                    }
                } else {
                    // Local Network QR Connect + On-demand Check Estimated Speed
                    Text(
                        text = state.pcConnectedName?.let {
                            "Paired with $it (${state.pcConfig.host}:${state.pcConfig.port})"
                        } ?: "Open 'Local Network (QR Connect)' on Tessura PC and scan the QR code.",
                        style = MaterialTheme.typography.bodySmall,
                        color = TextSecondary
                    )
                    Spacer(modifier = Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        FlatPrimaryButton(
                            text = "Scan PC QR Code",
                            onClick = onScanLanQr
                        )
                        OutlinedButton(
                            onClick = onCheckLanSpeed,
                            shape = RoundedCornerShape(6.dp),
                            border = BorderStroke(1.dp, ZincBorder),
                            elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
                        ) {
                            Text(if (state.speedTestRunning) "Checking…" else "Check Estimated Speed")
                        }
                    }

                    // Shown ONLY when user is in Local Network Connect AND explicitly clicked "Check Estimated Speed"
                    state.lanSpeedMeasurement?.let { m ->
                        Spacer(modifier = Modifier.height(8.dp))
                        val etaText = if (selectedTotalBytes > 0) {
                            " • Est. selected parts ETA: ${m.estimateEtaSeconds(selectedTotalBytes)}s"
                        } else ""
                        Text(
                            text = "Estimated Local Network Speed: %.2f MB/s (%.1f Mbps)%s".format(
                                m.megabytesPerSec,
                                m.megabitsPerSec,
                                etaText
                            ),
                            style = MaterialTheme.typography.bodySmall,
                            fontFamily = FontFamily.Monospace
                        )
                    }
                }
            }
        }

        // 2. Post-Download Action: Cut to PC vs Copy to PC + Auto-Extract + Archive Password
        item {
            FlatCard {
                Text(
                    text = "When Download Completes (PC Automation)",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold
                )
                Spacer(modifier = Modifier.height(8.dp))

                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    TransportChip(
                        label = "Cut to PC (Move)",
                        selected = state.transferAction == TransferAction.CUT_TO_PC,
                        onClick = {
                            onUpdateSyncOptions(
                                TransferAction.CUT_TO_PC,
                                state.autoExtractOnPc,
                                state.archivePassword
                            )
                        },
                        modifier = Modifier.weight(1f)
                    )
                    TransportChip(
                        label = "Copy to PC",
                        selected = state.transferAction == TransferAction.COPY_TO_PC,
                        onClick = {
                            onUpdateSyncOptions(
                                TransferAction.COPY_TO_PC,
                                state.autoExtractOnPc,
                                state.archivePassword
                            )
                        },
                        modifier = Modifier.weight(1f)
                    )
                }

                Spacer(modifier = Modifier.height(10.dp))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Automatically Extract on PC", style = MaterialTheme.typography.bodyMedium)
                        Text(
                            text = "Extracts multi-part .rar / .zip / .7z once all selected parts pass SHA-256 verification.",
                            style = MaterialTheme.typography.bodySmall,
                            color = TextSecondary
                        )
                    }
                    Switch(
                        checked = state.autoExtractOnPc,
                        onCheckedChange = {
                            onUpdateSyncOptions(state.transferAction, it, state.archivePassword)
                        }
                    )
                }

                Spacer(modifier = Modifier.height(10.dp))
                OutlinedTextField(
                    value = state.archivePassword,
                    onValueChange = { pw ->
                        onUpdateSyncOptions(state.transferAction, state.autoExtractOnPc, pw)
                    },
                    modifier = Modifier.fillMaxWidth(),
                    label = { Text("Archive Password (optional — can also be set on PC)") },
                    visualTransformation = PasswordVisualTransformation(),
                    singleLine = true
                )

                Spacer(modifier = Modifier.height(12.dp))
                FlatPrimaryButton(
                    text = "Transfer Selected Parts & Extract Now",
                    onClick = onSendSelectedNow,
                    modifier = Modifier.fillMaxWidth()
                )
            }
        }
    }
}

@Composable
private fun AddSegmentedDownloadDialog(
    initialUrl: String,
    onDismiss: () -> Unit,
    onConfirm: (
        urlsBlock: String,
        parallelConnections: Int,
        speedLimitKb: Long,
        referer: String,
        cookie: String,
        expectedSha256: String
    ) -> Unit
) {
    var urls by remember { mutableStateOf(initialUrl) }
    var connections by remember { mutableFloatStateOf(8f) }
    var speedLimitKbText by remember { mutableStateOf("") }
    var referer by remember { mutableStateOf("") }
    var cookie by remember { mutableStateOf("") }
    var sha256 by remember { mutableStateOf("") }

    Dialog(onDismissRequest = onDismiss) {
        Surface(
            shape = RoundedCornerShape(8.dp),
            color = ZincSurface,
            border = BorderStroke(1.dp, ZincBorder),
            tonalElevation = 0.dp,
            shadowElevation = 0.dp
        ) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Text(
                    text = "Add Multi-Part or Single Download",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold
                )
                OutlinedTextField(
                    value = urls,
                    onValueChange = { urls = it },
                    modifier = Modifier.fillMaxWidth(),
                    minLines = 3,
                    maxLines = 5,
                    label = { Text("Part URLs (one per line, e.g. robloxpart01..03)") }
                )

                Text(
                    text = "Parallel Connections per File: ${connections.toInt()}",
                    style = MaterialTheme.typography.bodySmall
                )
                Slider(
                    value = connections,
                    onValueChange = { connections = it },
                    valueRange = 1f..16f,
                    steps = 14
                )

                OutlinedTextField(
                    value = speedLimitKbText,
                    onValueChange = { speedLimitKbText = it.filter { ch -> ch.isDigit() } },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Speed Limit KB/s (leave empty for max speed)") }
                )

                OutlinedTextField(
                    value = referer,
                    onValueChange = { referer = it },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Referer Header (optional)") }
                )

                OutlinedTextField(
                    value = cookie,
                    onValueChange = { cookie = it },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Cookie Header (optional)") }
                )

                OutlinedTextField(
                    value = sha256,
                    onValueChange = { sha256 = it },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Expected SHA-256 (optional)") }
                )

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End
                ) {
                    TextButton(onClick = onDismiss) { Text("Cancel") }
                    Spacer(modifier = Modifier.width(8.dp))
                    FlatPrimaryButton(
                        text = "Start Download",
                        onClick = {
                            onConfirm(
                                urls,
                                connections.toInt(),
                                speedLimitKbText.toLongOrNull() ?: 0L,
                                referer,
                                cookie,
                                sha256
                            )
                        }
                    )
                }
            }
        }
    }
}

@Composable
private fun RefreshExpiredLinkDialog(
    task: DownloadTask,
    onDismiss: () -> Unit,
    onConfirmNewUrl: (String) -> Unit
) {
    var newUrl by remember { mutableStateOf(task.url) }

    Dialog(onDismissRequest = onDismiss) {
        Surface(
            shape = RoundedCornerShape(8.dp),
            color = ZincSurface,
            border = BorderStroke(1.dp, ZincBorder),
            tonalElevation = 0.dp,
            shadowElevation = 0.dp
        ) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Text(
                    text = "Fast Resume — Update Changed Link",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold
                )
                Text(
                    text = "File: ${task.fileName} (${formatBytes(task.downloadedBytes)} saved). Paste the new link for the same file to verify boundary bytes and resume without losing progress.",
                    style = MaterialTheme.typography.bodySmall,
                    color = TextSecondary
                )
                OutlinedTextField(
                    value = newUrl,
                    onValueChange = { newUrl = it },
                    modifier = Modifier.fillMaxWidth(),
                    label = { Text("New Direct URL") }
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End
                ) {
                    TextButton(onClick = onDismiss) { Text("Cancel") }
                    Spacer(modifier = Modifier.width(8.dp))
                    FlatPrimaryButton(
                        text = "Verify & Resume",
                        onClick = { onConfirmNewUrl(newUrl.trim()) }
                    )
                }
            }
        }
    }
}

@Composable
private fun FlatCard(content: @Composable () -> Unit) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(6.dp),
        color = ZincSurface,
        border = BorderStroke(1.dp, ZincBorder),
        tonalElevation = 0.dp,
        shadowElevation = 0.dp
    ) {
        Column(modifier = Modifier.padding(14.dp)) {
            content()
        }
    }
}

@Composable
private fun FlatPrimaryButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier
) {
    Button(
        onClick = onClick,
        modifier = modifier,
        shape = RoundedCornerShape(6.dp),
        colors = ButtonDefaults.buttonColors(containerColor = FlatBlue, contentColor = Color.White),
        elevation = ButtonDefaults.buttonElevation(0.dp, 0.dp, 0.dp)
    ) {
        Text(text = text, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
private fun TransportChip(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier
) {
    val bg = if (selected) FlatBlue else Color(0xFF20242A)
    val border = if (selected) FlatBlue else ZincBorder
    Surface(
        onClick = onClick,
        modifier = modifier,
        shape = RoundedCornerShape(6.dp),
        color = bg,
        border = BorderStroke(1.dp, border),
        tonalElevation = 0.dp,
        shadowElevation = 0.dp
    ) {
        Row(
            modifier = Modifier.padding(vertical = 10.dp, horizontal = 12.dp),
            horizontalArrangement = Arrangement.Center
        ) {
            Text(text = label, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
        }
    }
}

private fun formatBytes(bytes: Long): String {
    if (bytes <= 0L) return "0 B"
    val kb = 1024.0
    val mb = kb * 1024.0
    val gb = mb * 1024.0
    return when {
        bytes >= gb -> "%.2f GB".format(bytes / gb)
        bytes >= mb -> "%.2f MB".format(bytes / mb)
        bytes >= kb -> "%.1f KB".format(bytes / kb)
        else -> "$bytes B"
    }
}
