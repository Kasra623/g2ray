package com.tessura.mobile.engine

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * Lightweight SQLite state persistence for DownloadTask + per-segment byte offsets,
 * enabling instant crash-safe fast resume and URL link-refresh without losing progress.
 */
class DownloadStateStore(context: Context) :
    SQLiteOpenHelper(context, "tessura_downloads.db", null, 1) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS download_tasks (
                task_id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                file_name TEXT NOT NULL,
                target_path TEXT NOT NULL,
                total_bytes INTEGER NOT NULL,
                supports_ranges INTEGER NOT NULL,
                etag TEXT,
                last_modified TEXT,
                status TEXT NOT NULL,
                downloaded_bytes INTEGER NOT NULL,
                sha256_hex TEXT,
                error_message TEXT,
                options_json TEXT NOT NULL,
                segments_json TEXT NOT NULL,
                pc_rule_json TEXT NOT NULL,
                pc_sync_status TEXT NOT NULL
            )
            """.trimIndent()
        )
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    @Synchronized
    fun upsertTask(task: DownloadTask) {
        val optsJson = JSONObject().apply {
            put("parallelConnections", task.options.parallelConnections)
            put("dynamicSegmentSplitting", task.options.dynamicSegmentSplitting)
            put("speedLimitBytesPerSec", task.options.speedLimitBytesPerSec)
            put("maxRetries", task.options.maxRetries)
            put("baseRetryDelayMs", task.options.baseRetryDelayMs)
            put("customUserAgent", task.options.customUserAgent)
            put("referer", task.options.referer ?: JSONObject.NULL)
            put("cookieHeader", task.options.cookieHeader ?: JSONObject.NULL)
            put("expectedChecksumSha256", task.options.expectedChecksumSha256 ?: JSONObject.NULL)
            put("wifiOnly", task.options.wifiOnly)
        }

        val segArr = JSONArray()
        synchronized(task.segments) {
            for (seg in task.segments) {
                segArr.put(
                    JSONObject().apply {
                        put("id", seg.id)
                        put("startOffset", seg.startOffset)
                        put("currentOffset", seg.currentOffset)
                        put("endOffsetInclusive", seg.endOffsetInclusive)
                    }
                )
            }
        }

        val ruleJson = JSONObject().apply {
            put("selectedForPc", task.pcRule.selectedForPc)
            put("action", task.pcRule.action.name)
            put("autoExtractOnPc", task.pcRule.autoExtractOnPc)
            put("archivePassword", task.pcRule.archivePassword ?: JSONObject.NULL)
        }

        writableDatabase.execSQL(
            """
            INSERT OR REPLACE INTO download_tasks (
                task_id, url, file_name, target_path, total_bytes, supports_ranges,
                etag, last_modified, status, downloaded_bytes, sha256_hex, error_message,
                options_json, segments_json, pc_rule_json, pc_sync_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """.trimIndent(),
            arrayOf(
                task.taskId,
                task.url,
                task.fileName,
                task.targetFile.absolutePath,
                task.totalBytes,
                if (task.supportsRanges) 1 else 0,
                task.etag,
                task.lastModified,
                task.status.name,
                task.downloadedBytes,
                task.sha256Hex,
                task.errorMessage,
                optsJson.toString(),
                segArr.toString(),
                ruleJson.toString(),
                task.pcSyncStatus
            )
        )
    }

    @Synchronized
    fun loadAllTasks(): List<DownloadTask> {
        val result = mutableListOf<DownloadTask>()
        readableDatabase.rawQuery("SELECT * FROM download_tasks ORDER BY rowid ASC", null).use { c ->
            while (c.moveToNext()) {
                val fileName = c.getString(c.getColumnIndexOrThrow("file_name"))
                val optsObj = JSONObject(c.getString(c.getColumnIndexOrThrow("options_json")))
                val options = DownloadOptions(
                    parallelConnections = optsObj.optInt("parallelConnections", 8),
                    dynamicSegmentSplitting = optsObj.optBoolean("dynamicSegmentSplitting", true),
                    speedLimitBytesPerSec = optsObj.optLong("speedLimitBytesPerSec", 0L),
                    maxRetries = optsObj.optInt("maxRetries", 8),
                    baseRetryDelayMs = optsObj.optLong("baseRetryDelayMs", 1500L),
                    customUserAgent = optsObj.optString("customUserAgent"),
                    referer = optsObj.optString("referer").takeIf { it.isNotEmpty() && it != "null" },
                    cookieHeader = optsObj.optString("cookieHeader").takeIf { it.isNotEmpty() && it != "null" },
                    expectedChecksumSha256 = optsObj.optString("expectedChecksumSha256").takeIf { it.isNotEmpty() && it != "null" },
                    wifiOnly = optsObj.optBoolean("wifiOnly", false)
                )

                val segArr = JSONArray(c.getString(c.getColumnIndexOrThrow("segments_json")))
                val segments = mutableListOf<DownloadSegment>()
                for (i in 0 until segArr.length()) {
                    val s = segArr.getJSONObject(i)
                    segments.add(
                        DownloadSegment(
                            id = s.getInt("id"),
                            startOffset = s.getLong("startOffset"),
                            currentOffset = s.getLong("currentOffset"),
                            endOffsetInclusive = s.getLong("endOffsetInclusive")
                        )
                    )
                }

                val ruleObj = JSONObject(c.getString(c.getColumnIndexOrThrow("pc_rule_json")))
                val rule = PcPostDownloadRule(
                    selectedForPc = ruleObj.optBoolean("selectedForPc", true),
                    action = TransferAction.valueOf(ruleObj.optString("action", TransferAction.CUT_TO_PC.name)),
                    autoExtractOnPc = ruleObj.optBoolean("autoExtractOnPc", true),
                    archivePassword = ruleObj.optString("archivePassword").takeIf { it.isNotEmpty() && it != "null" }
                )

                val savedStatus = DownloadStatus.valueOf(c.getString(c.getColumnIndexOrThrow("status")))
                val resumedStatus = if (savedStatus == DownloadStatus.DOWNLOADING || savedStatus == DownloadStatus.PROBING) {
                    DownloadStatus.PAUSED
                } else {
                    savedStatus
                }

                result.add(
                    DownloadTask(
                        taskId = c.getString(c.getColumnIndexOrThrow("task_id")),
                        url = c.getString(c.getColumnIndexOrThrow("url")),
                        fileName = fileName,
                        targetFile = File(c.getString(c.getColumnIndexOrThrow("target_path"))),
                        totalBytes = c.getLong(c.getColumnIndexOrThrow("total_bytes")),
                        supportsRanges = c.getInt(c.getColumnIndexOrThrow("supports_ranges")) == 1,
                        etag = c.getString(c.getColumnIndexOrThrow("etag")),
                        lastModified = c.getString(c.getColumnIndexOrThrow("last_modified")),
                        partDescriptor = ArchivePartDetector.parse(fileName),
                        options = options,
                        status = resumedStatus,
                        downloadedBytes = c.getLong(c.getColumnIndexOrThrow("downloaded_bytes")),
                        sha256Hex = c.getString(c.getColumnIndexOrThrow("sha256_hex")),
                        errorMessage = c.getString(c.getColumnIndexOrThrow("error_message")),
                        segments = segments,
                        pcRule = rule,
                        pcSyncStatus = c.getString(c.getColumnIndexOrThrow("pc_sync_status"))
                    )
                )
            }
        }
        return result
    }

    @Synchronized
    fun deleteTask(taskId: String) {
        writableDatabase.delete("download_tasks", "task_id = ?", arrayOf(taskId))
    }
}
