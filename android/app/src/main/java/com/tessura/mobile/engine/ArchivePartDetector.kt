package com.tessura.mobile.engine

import java.io.File

/**
 * Multi-part archive detector & grouper for Android downloads.
 *
 * Recognizes all standard split/multi-volume conventions:
 *   - robloxpart01.rar, robloxpart02.rar ...
 *   - robloxpart1.zip, robloxpart2.zip ...
 *   - eldenringpart05.rar, eldenring.part05.rar ...
 *   - game.zip.001, game.7z.001, game.z01, game.r00 ...
 */
data class ArchivePartDescriptor(
    val fileName: String,
    val groupName: String,
    val format: String, // "rar" | "zip" | "7z" | "split"
    val partNumber: Int,
    val isMultipart: Boolean
)

object ArchivePartDetector {
    private val extNumericRegex =
        Regex("""^(?<base>.+?)\.(?<fmt>zip|7z|rar)\.(?<num>\d{2,5})$""", RegexOption.IGNORE_CASE)

    private val partArchiveRegex =
        Regex("""^(?<base>.+?)[._\-\s]*part[._\-\s]*(?<num>\d{1,5})\.(?<fmt>rar|zip|7z)$""", RegexOption.IGNORE_CASE)

    private val splitZRegex =
        Regex("""^(?<base>.+?)\.z(?<num>\d{2,4})$""", RegexOption.IGNORE_CASE)

    private val splitRRegex =
        Regex("""^(?<base>.+?)\.r(?<num>\d{2,4})$""", RegexOption.IGNORE_CASE)

    private val singleArchiveRegex =
        Regex("""^(?<base>.+?)\.(?<fmt>rar|zip|7z)$""", RegexOption.IGNORE_CASE)

    private val rawSplitRegex =
        Regex("""^(?<base>.+?)\.(?<num>\d{3,5})$""", RegexOption.IGNORE_CASE)

    fun parse(rawFileName: String): ArchivePartDescriptor? {
        val name = File(rawFileName.trim()).name
        if (name.isEmpty()) return null

        extNumericRegex.matchEntire(name)?.let { m ->
            val base = cleanGroup(m.groups["base"]!!.value)
            val fmt = m.groups["fmt"]!!.value.lowercase()
            val num = m.groups["num"]!!.value.toInt()
            return ArchivePartDescriptor(name, base, fmt, num, isMultipart = true)
        }

        partArchiveRegex.matchEntire(name)?.let { m ->
            val base = cleanGroup(m.groups["base"]!!.value)
            val fmt = m.groups["fmt"]!!.value.lowercase()
            val num = m.groups["num"]!!.value.toInt()
            return ArchivePartDescriptor(name, base, fmt, num, isMultipart = true)
        }

        splitZRegex.matchEntire(name)?.let { m ->
            val base = cleanGroup(m.groups["base"]!!.value)
            val num = m.groups["num"]!!.value.toInt()
            return ArchivePartDescriptor(name, base, "zip", num, isMultipart = true)
        }

        splitRRegex.matchEntire(name)?.let { m ->
            val base = cleanGroup(m.groups["base"]!!.value)
            val num = m.groups["num"]!!.value.toInt()
            return ArchivePartDescriptor(name, base, "rar", num + 2, isMultipart = true)
        }

        singleArchiveRegex.matchEntire(name)?.let { m ->
            val base = cleanGroup(m.groups["base"]!!.value)
            val fmt = m.groups["fmt"]!!.value.lowercase()
            return ArchivePartDescriptor(name, base, fmt, 1, isMultipart = false)
        }

        rawSplitRegex.matchEntire(name)?.let { m ->
            val base = cleanGroup(m.groups["base"]!!.value)
            val num = m.groups["num"]!!.value.toInt()
            return ArchivePartDescriptor(name, base, "split", num, isMultipart = true)
        }

        return null
    }

    private fun cleanGroup(raw: String): String =
        raw.trim(' ', '.', '_', '-').ifEmpty { raw }
}
