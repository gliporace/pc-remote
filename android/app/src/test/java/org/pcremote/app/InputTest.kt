package org.pcremote.app

import androidx.compose.ui.geometry.Offset
import org.junit.Assert.assertEquals
import org.junit.Test

/** What doesn't need the app to run. */
class InputTest {
    @Test
    fun pointerSpeed() {
        val slow = pointerMovement(Offset(1f, 0f), 16)
        val fast = pointerMovement(Offset(40f, 0f), 16)
        assert(slow.x in 1f..1.2f)
        assertEquals(160f, fast.x)
    }

    @Test
    fun keystrokes() {
        assertEquals("c", keystrokes("ab", "abc"))
        assertEquals("\b\bxc", keystrokes("abc", "axc"))
        assertEquals("\b", keystrokes("a😀", "a"))
        assertEquals("\b😁", keystrokes("a😀", "a😁")) // they start with the same surrogate
        assertEquals("", keystrokes("a", "a"))
    }
}
