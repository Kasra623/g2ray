package com.tessura.mobile

import com.tessura.mobile.engine.ArchivePartDetector
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ArchivePartDetectorTest {
    @Test
    fun parsesZeroPaddedAndUnpaddedMultiPartNames() {
        val p01 = ArchivePartDetector.parse("robloxpart01.zip")
        assertNotNull(p01)
        assertEquals("roblox", p01!!.groupName)
        assertEquals(1, p01.partNumber)
        assertEquals("zip", p01.format)
        assertTrue(p01.isMultipart)

        val p1 = ArchivePartDetector.parse("robloxpart1.rar")
        assertNotNull(p1)
        assertEquals("roblox", p1!!.groupName)
        assertEquals(1, p1.partNumber)
        assertEquals("rar", p1.format)

        val elden05 = ArchivePartDetector.parse("eldenringpart05.rar")
        assertNotNull(elden05)
        assertEquals("eldenring", elden05!!.groupName)
        assertEquals(5, elden05.partNumber)
    }
}
