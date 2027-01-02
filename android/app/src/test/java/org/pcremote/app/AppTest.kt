package org.pcremote.app

import android.graphics.Bitmap
import android.graphics.Canvas
import android.os.Looper
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import java.io.File
import java.util.concurrent.TimeUnit
import org.junit.Assert.assertEquals
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.RuleChain
import org.junit.rules.TestRule
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Drives the app against the real service, started with "tests/test_service.py --serve DIRECTORY".
 * The app runs in Italian here, which also checks the translation.
 * Skipped unless PC_REMOTE_DIRECTORY is set to that directory.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [35], qualifiers = "it-w411dp-h891dp-xhdpi")
class AppTest {
    private val directory: String? = System.getenv("PC_REMOTE_DIRECTORY")
    private val compose = createAndroidComposeRule<MainActivity>()

    @get:Rule
    val rules: TestRule = RuleChain.outerRule { base, _ ->
        object : org.junit.runners.model.Statement() {
            override fun evaluate() {
                assumeTrue(directory != null)
                base.evaluate()
            }
        }
    }.around(compose)

    private fun waitUntil(condition: () -> Boolean) = compose.waitUntil(15_000) {
        // The clock of Android doesn't advance by itself, delays in the view model would never end
        shadowOf(Looper.getMainLooper()).idleFor(20, TimeUnit.MILLISECONDS)
        condition()
    }

    private fun waitFor(text: String) =
        waitUntil { compose.onAllNodes(hasText(text, substring = true)).fetchSemanticsNodes().isNotEmpty() }

    private fun click(text: String) {
        waitUntil { compose.onAllNodes(hasText(text) and hasClickAction()).fetchSemanticsNodes().isNotEmpty() }
        val node = compose.onAllNodes(hasText(text) and hasClickAction()).onLast()
        runCatching { node.performScrollTo() } // not everything is in a scrollable page
        node.performClick()
    }

    private fun shot(name: String) {
        compose.waitForIdle()
        val view = compose.activity.window.decorView
        val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        compose.runOnUiThread { view.draw(Canvas(bitmap)) }
        File(directory, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    @Test
    fun remote() {
        androidx.test.espresso.IdlingPolicies.setMasterPolicyTimeout(10, TimeUnit.SECONDS)
        click("Aggiungi un computer")
        compose.onNode(hasSetTextAction()).performTextInput("127.0.0.1:18770")
        click("Continua")
        waitFor("compaia lo stesso codice")
        // Both show the same code
        val file = File(directory, "code")
        waitUntil { file.exists() && file.length() > 0 }
        waitFor(file.readText())
        shot("1-code")
        File(directory, "accept").createNewFile()

        waitFor("Questo nome vale solo")
        compose.onNode(hasSetTextAction()).performTextReplacement("Salotto")
        click("Salva")
        waitFor("App allowed")
        shot("2-details")
        click("App allowed")
        waitFor("App allowed avviato")

        // What's typed gets to the computer, in order
        fun typed(text: String) = waitUntil { File(directory, "typed").run { exists() && readText() == text } }
        fun key(name: String) = compose.onNodeWithContentDescription(name).performScrollTo().performClick()
        val field = compose.onNode(hasSetTextAction())
        click("Tastiera")
        waitFor("Tastiera di Salotto")
        field.assertIsFocused()
        "Perchè".forEach { field.performTextInput(it.toString()) }
        field.performTextReplacement("Perché 😀")
        typed("Perché 😀")
        shot("9-keyboard")
        key("Cancella indietro")
        field.performTextInput("ok")
        typed("Perché ok")
        field.performImeAction()
        typed("Perché ok\n")
        field.assertTextContains("")
        key("Cancella indietro")
        typed("Perché ok")
        key("Freccia sinistra")
        key("Inizio riga")
        waitUntil { File(directory, "keys").run { exists() && readText() == "left home" } }
        val long = "Un testo lungo 😀 ".repeat(40)
        field.performTextInput(long)
        typed("Perché ok$long")
        compose.onNodeWithContentDescription("Indietro").performClick()
        waitFor("Alimentazione")

        // Mouse: where the pointer would be, the wheels, then the buttons
        fun mouse() = File(directory, "mouse").run { if (exists()) readLines() else listOf("0 0 0 0") }
        fun position() = mouse()[0].split(" ").map { it.toInt() }
        fun buttons() = mouse().drop(1)
        click("Mouse")
        waitFor("Mouse di Salotto")
        // A message would cover the buttons
        compose.runOnUiThread { androidx.lifecycle.ViewModelProvider(compose.activity)[AppViewModel::class.java].message = null }
        shot("11-mouse")
        val pad = compose.onNodeWithContentDescription("Touchpad")
        pad.performTouchInput { click() }
        waitUntil { buttons() == listOf("left click") }
        pad.performTouchInput {
            down(0, center)
            down(1, center + androidx.compose.ui.geometry.Offset(150f, 0f))
            advanceEventTime(50)
            up(0)
            up(1)
        }
        waitUntil { buttons().drop(1) == listOf("right click") }
        assertEquals(listOf(0, 0, 0, 0), position())
        pad.performTouchInput { swipe(center, center + androidx.compose.ui.geometry.Offset(200f, -100f), 200) }
        waitUntil { position()[0] > 50 && position()[1] < -25 }
        assertEquals(listOf(0, 0), position().drop(2))
        // Two fingers up: the page goes down
        val before2 = position().take(2)
        pad.performTouchInput {
            val side = androidx.compose.ui.geometry.Offset(150f, 0f)
            val step = androidx.compose.ui.geometry.Offset(0f, -30f)
            down(0, center)
            down(1, center + side)
            repeat(10) {
                updatePointerBy(0, step)
                updatePointerBy(1, step)
                move()
            }
            up(0)
            up(1)
        }
        waitUntil { position()[2] < -3 }
        assertEquals(before2 + 0, position().run { take(2) + last() })
        assertEquals(2, buttons().size)
        // Touch for a while and drag
        pad.performTouchInput { down(center) }
        compose.mainClock.advanceTimeBy(600)
        waitUntil { buttons().drop(2) == listOf("left press") }
        pad.performTouchInput { moveBy(androidx.compose.ui.geometry.Offset(100f, 0f)) }
        waitUntil { position()[0] > before2[0] }
        pad.performTouchInput { up() }
        waitUntil { buttons().drop(2) == listOf("left press", "left release") }
        compose.onNodeWithText("Destro").performTouchInput { click() }
        waitUntil { buttons().drop(4) == listOf("right press", "right release") }
        compose.onNodeWithContentDescription("Tastiera").performClick()
        waitFor("Tastiera di Salotto")
        compose.onNodeWithContentDescription("Indietro").performClick()
        waitFor("Alimentazione")

        // Background
        fun wallpaper() = File(directory, "wallpaper").readText()
        fun selected(name: String) = waitUntil {
            compose.onAllNodes(hasText(name) and isSelected() and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        val before = wallpaper()
        click("Sfondo")
        waitFor("Sfondo di Salotto")
        selected("Quello di prima")
        waitFor("I miei sfondi")
        waitFor("Sfondi del sistema")
        click("Sea è")
        selected("Sea è")
        fun slideshow(on: Boolean) = waitUntil {
            val node = hasText("Presentazione") and isEnabled() and if (on) isOn() else isOff()
            compose.onAllNodes(node).fetchSemanticsNodes().isNotEmpty()
        }
        slideshow(false)
        click("Presentazione")
        slideshow(true)
        click("Green & blue")
        slideshow(false) // choosing one stops it
        selected("Green & blue")
        waitUntil { wallpaper().endsWith("/green.jpg") }
        // A photo taken with the phone upright: the camera saves it lying down, with a note
        val photo = File(directory, "photo.jpg")
        Bitmap.createBitmap(6000, 3000, Bitmap.Config.ARGB_8888).run {
            eraseColor(android.graphics.Color.rgb(230, 160, 30))
            photo.outputStream().use { compress(Bitmap.CompressFormat.JPEG, 90, it) }
        }
        android.media.ExifInterface(photo.path).run {
            setAttribute("Orientation", "6")
            saveAttributes()
        }
        val viewModel = androidx.lifecycle.ViewModelProvider(compose.activity)[AppViewModel::class.java]
        compose.runOnUiThread { viewModel.sendWallpaper(viewModel.computers.single(), android.net.Uri.fromFile(photo)) }
        selected("Foto del telefono")
        waitUntil { "/wallpapers/" in wallpaper() }
        val size = android.graphics.BitmapFactory.Options().apply { inJustDecodeBounds = true }
        android.graphics.BitmapFactory.decodeFile(wallpaper().removePrefix("file://"), size)
        assertEquals(1920 to 3840, size.outWidth to size.outHeight)
        Thread.sleep(1000) // the thumbnails
        shot("10-background")
        compose.runOnUiThread { viewModel.sendWallpaper(viewModel.computers.single(), android.net.Uri.fromFile(File(directory, "code"))) }
        waitFor("Questa immagine non si può usare")
        compose.runOnUiThread { viewModel.message = null } // it would cover the buttons at the bottom
        click("Quello di prima")
        selected("Quello di prima")
        waitUntil { wallpaper() == before }
        compose.onNodeWithContentDescription("Indietro").performClick()
        waitFor("Alimentazione")

        click("Spegni")
        waitFor("Spegnere Salotto?")
        click("Annulla")
        compose.onAllNodes(hasText("Si spegne", substring = true)).assertCountEquals(0)
        click("Spegni")
        waitFor("Spegnere Salotto?")
        click("Spegni")
        waitFor("Si spegne tra")
        shot("3-pending")
        click("Annulla")
        waitUntil { compose.onAllNodes(hasText("Si spegne", substring = true)).fetchSemanticsNodes().isEmpty() }
        click("Sospendi")
        waitFor("Sospendere Salotto?")
        click("Sospendi")
        waitUntil { File(directory, "suspend").exists() }
        assert(!File(directory, "shutdown").exists())

        waitFor("Processore")
        waitFor("Acceso da")
        waitFor("2 aggiornamenti disponibili")
        waitFor("1 di sicurezza")
        click("Mostra l’elenco")
        waitFor("libexample 1.2-3")
        shot("5-updates")
        click("Installa")
        waitFor("Installare tutti gli aggiornamenti?")
        click("Installa")
        waitFor("Installazione…")
        compose.onNode(hasText("Spegni") and hasClickAction()).assertIsNotEnabled()
        shot("6-installing")
        waitFor("È tutto aggiornato")
        compose.onNode(hasText("Spegni") and hasClickAction()).assertIsEnabled()

        compose.onNodeWithContentDescription("Indietro").performClick()
        waitFor("Acceso")
        shot("4-home")

        // Turned off: the address is this computer, so it still answers to ping
        val udp = java.net.DatagramSocket(0, java.net.InetAddress.getByName("127.0.0.1")).apply { soTimeout = 5000 }
        val app = androidx.lifecycle.ViewModelProvider(compose.activity)[AppViewModel::class.java]
        app.wakePort = udp.localPort
        assertEquals(WakeAddress("02:00:00:aa:bb:cc", "127.0.0.1"), app.computers.single().wake)
        click("Salotto")
        File(directory, "off").createNewFile()
        waitFor("Acceso, ma PC Remote non risponde")
        shot("7-off")
        click("Accendi")
        waitFor("Accensione in corso")
        val packet = java.net.DatagramPacket(ByteArray(200), 200)
        udp.use { it.receive(packet) }
        assertEquals("ff".repeat(6) + "020000aabbcc".repeat(16), packet.data.copyOf(packet.length).toHex())
        shot("8-waking")
        File(directory, "on").createNewFile()
        waitFor("Processore")
        waitUntil { app.waking.isEmpty() }
        // Nothing answers at this address, which is reserved for documentation
        assertEquals(false, kotlinx.coroutines.runBlocking { answersPing("192.0.2.1") })

        // Another certificate at the same address isn't trusted
        val model = androidx.lifecycle.ViewModelProvider(compose.activity)[AppViewModel::class.java]
        val computer = model.computers.single()
        val impostor = computer.copy(fingerprint = "00".repeat(32))
        val error = kotlinx.coroutines.runBlocking { runCatching { Api(impostor).state() }.exceptionOrNull() }
        assertEquals("unexpected certificate", generateSequence(error) { it.cause }.last().message)
        // The computers are remembered
        assertEquals(model.computers, AppViewModel(compose.activity.application).computers)
    }
}
