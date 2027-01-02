package org.pcremote.app

import android.app.Application
import android.content.Context
import android.graphics.Bitmap
import android.graphics.drawable.BitmapDrawable
import android.net.Uri
import android.os.Build
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import coil.ImageLoader
import coil.request.CachePolicy
import coil.request.ImageRequest
import coil.size.Precision
import coil.size.Scale
import java.io.ByteArrayOutputStream
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

sealed interface Status {
    data object Loading : Status
    data object Offline : Status

    /** Something answers at its address, but not PC Remote: probably nobody has logged in. */
    data object NotReady : Status
    data object Unpaired : Status
    data class Online(val state: ComputerState) : Status
}

sealed interface Screen {
    data object Home : Screen
    data object Add : Screen

    /** The code is null until it has been computed. */
    data class Pair(val host: Host, val code: String?) : Screen
    data class Details(val fingerprint: String) : Screen

    /** Also shown after pairing, to check the name. */
    data class Rename(val fingerprint: String) : Screen
    data class Keyboard(val fingerprint: String) : Screen
    data class Mouse(val fingerprint: String) : Screen
    data class Background(val fingerprint: String) : Screen
}

data class Message(val text: Int, val argument: String? = null)

fun errorMessage(error: IOException) = Message(
    when ((error as? ApiException)?.code) {
        null -> R.string.error_unreachable
        "pairing_closed" -> R.string.error_pairing_closed
        "pairing_busy" -> R.string.error_pairing_busy
        "rejected" -> R.string.error_rejected
        "insecure" -> R.string.error_insecure
        "updating" -> R.string.error_updating
        "updates_disabled" -> R.string.updates_disabled
        "update_failed" -> R.string.error_update_failed
        "forbidden" -> R.string.error_forbidden
        "bad_image" -> R.string.error_image
        "not_pc_remote" -> R.string.error_not_pc_remote
        else -> R.string.error_generic
    }
)

class AppViewModel(application: Application) : AndroidViewModel(application) {
    private val preferences = application.getSharedPreferences("computers", Context.MODE_PRIVATE)

    var computers by mutableStateOf(load())
        private set
    val statuses = mutableStateMapOf<String, Status>()
    /** The computers which are being turned on. */
    val waking = mutableStateListOf<String>()
    val discovered = mutableStateListOf<Host>()
    var screen by mutableStateOf<Screen>(Screen.Home)
        private set
    var message by mutableStateOf<Message?>(null)

    internal var wakePort = 9 // changed by the tests
    private val apis = HashMap<Computer, Api>()
    private var pairing: Job? = null

    fun find(fingerprint: String) = computers.find { it.fingerprint == fingerprint }

    fun api(computer: Computer): Api = apis.getOrPut(computer.copy(label = "", wake = null)) { Api(computer) }

    private fun load(): List<Computer> {
        val array = JSONArray(preferences.getString("computers", "[]"))
        return List(array.length()) {
            array.getJSONObject(it).run {
                Computer(
                    getString("fingerprint"), getString("name"), getString("label"),
                    getString("address"), getInt("port"), getString("token"),
                    if (has("mac")) WakeAddress(getString("mac"), getString("broadcast")) else null,
                )
            }
        }
    }

    private fun save(new: List<Computer>) {
        val array = JSONArray()
        for (computer in new) {
            array.put(
                JSONObject(
                    mapOf(
                        "fingerprint" to computer.fingerprint, "name" to computer.name, "label" to computer.label,
                        "address" to computer.address, "port" to computer.port, "token" to computer.token,
                        "mac" to computer.wake?.mac, "broadcast" to computer.wake?.broadcast,
                    ).filterValues { it != null }
                )
            )
        }
        preferences.edit().putString("computers", array.toString()).apply()
        computers = new
    }

    // Navigation

    fun show(new: Screen) {
        pairing?.cancel()
        screen = new
    }

    /** Returns to the previous screen. */
    fun back() = show(
        when (val here = screen) {
            is Screen.Pair -> Screen.Add
            is Screen.Rename -> Screen.Details(here.fingerprint)
            is Screen.Keyboard -> Screen.Details(here.fingerprint)
            is Screen.Background -> Screen.Details(here.fingerprint)
            is Screen.Mouse -> Screen.Details(here.fingerprint)
            else -> Screen.Home
        }
    )

    // Computers

    /** Looks for computers, to add them and to follow those which got another address. */
    suspend fun discover() {
        discoverHosts(getApplication()).collect { hosts ->
            discovered.clear()
            discovered.addAll(hosts)
            // Whoever answers there still has to prove its identity with its certificate
            val updated = computers.map { computer ->
                val host = hosts.find { it.fingerprint == computer.fingerprint }
                if (host == null) computer else computer.copy(name = host.name, address = host.address, port = host.port)
            }
            if (updated != computers) save(updated)
        }
    }

    fun pair(typed: String) {
        val text = typed.trim().removePrefix("https://").trimEnd('/')
        val port = if (':' in text) text.substringAfter(':').toIntOrNull() else DEFAULT_PORT
        val name = text.substringBefore(':')
        if (name.isEmpty() || port == null || port !in 1..65535) {
            message = Message(R.string.error_not_pc_remote)
        } else {
            pair(Host(name, name, port))
        }
    }

    fun pair(host: Host) {
        show(Screen.Pair(host, null))
        pairing = viewModelScope.launch {
            try {
                // Any certificate is accepted here: comparing the codes tells if it's the right one
                val (fingerprint, name, token) = Api(host.address, host.port, null)
                    .pair("${Build.MANUFACTURER} ${Build.MODEL}".trim()) { screen = Screen.Pair(host, it) }
                val old = find(fingerprint)
                val new = Computer(fingerprint, name, old?.label ?: name, host.address, host.port, token, old?.wake)
                save(if (old == null) computers + new else computers.map { if (it.fingerprint == fingerprint) new else it })
                statuses[fingerprint] = Status.Loading
                screen = if (old == null) Screen.Rename(fingerprint) else Screen.Details(fingerprint)
            } catch (e: CancellationException) {
                throw e
            } catch (e: IOException) {
                message = errorMessage(e)
                screen = Screen.Add
            } catch (e: IllegalArgumentException) { // not a valid address
                message = Message(R.string.error_not_pc_remote)
                screen = Screen.Add
            }
        }
    }

    /** Changes the name of a computer in the app only. An empty one restores its own name. */
    fun rename(computer: Computer, label: String) {
        val new = label.trim().ifEmpty { computer.name }
        save(computers.map { if (it.fingerprint == computer.fingerprint) it.copy(label = new) else it })
        show(Screen.Details(computer.fingerprint))
    }

    fun remove(computer: Computer) {
        save(computers.filter { it.fingerprint != computer.fingerprint })
        statuses.remove(computer.fingerprint)
        show(Screen.Home)
    }

    // State

    /** Follows the computers on screen, for as long as it runs. */
    suspend fun poll(fingerprint: String?) {
        while (true) {
            coroutineScope {
                computers.filter { fingerprint == null || it.fingerprint == fingerprint }.forEach { launch { refresh(it) } }
            }
            delay(if (fingerprint == null) 4000 else 1000)
        }
    }

    private suspend fun refresh(computer: Computer) {
        val status = try {
            Status.Online(api(computer).state())
        } catch (e: ApiException) {
            if (e.code == "unauthorized") Status.Unpaired else Status.Offline
        } catch (e: IOException) {
            if (answersPing(computer.address)) Status.NotReady else Status.Offline
        }
        // It may have been removed or paired again in the meantime
        val current = find(computer.fingerprint)
        if (current?.token != computer.token) return
        statuses[computer.fingerprint] = status
        // Remembered for when it's off
        if (status is Status.Online && status.state.wake != current.wake) {
            save(computers.map { if (it === current) it.copy(wake = status.state.wake) else it })
        }
    }

    private fun request(computer: Computer, block: suspend (Api) -> Unit) {
        viewModelScope.launch {
            try {
                block(api(computer))
            } catch (e: IOException) {
                message = errorMessage(e)
            }
            refresh(computer)
        }
    }

    fun launch(computer: Computer, app: RemoteApp) = request(computer) {
        it.launch(app)
        message = Message(R.string.launched, app.name)
    }

    fun power(computer: Computer, action: PowerAction) = request(computer) { it.power(action) }

    /** Turns on a computer and waits for it. */
    fun wake(computer: Computer) {
        val address = computer.wake ?: return
        val id = computer.fingerprint
        if (id in waking) return
        waking += id
        viewModelScope.launch {
            try {
                val before = statuses[id]
                repeat(60) { attempt ->
                    // Some get lost, and a computer which is still turning off ignores them
                    if (attempt < 10) wake(address, wakePort)
                    delay(3000)
                    refresh(find(id) ?: return@launch)
                    val now = statuses[id]
                    if (now is Status.Online || now == Status.Unpaired || (now == Status.NotReady && before != now)) return@launch
                }
                message = Message(R.string.wake_failed, computer.label)
            } catch (e: IOException) {
                message = Message(R.string.error_network)
            } finally {
                waking -= id
            }
        }
    }

    fun update(computer: Computer, upgrade: Boolean) = request(computer) { it.update(upgrade) }

    // Keyboard

    private sealed interface Stroke {
        val computer: Computer

        data class Text(override val computer: Computer, val text: String) : Stroke
        data class Special(override val computer: Computer, val key: Key) : Stroke
    }

    private val strokes = ArrayDeque<Stroke>()
    private var typing: Job? = null

    /** Increased when something wasn't typed: what's on the computer isn't known anymore. */
    var typingErrors by mutableStateOf(0)
        private set

    fun type(computer: Computer, text: String) {
        if (text.isEmpty()) return
        // While the computer is busy, join what comes next
        val last = strokes.lastOrNull()
        if (last is Stroke.Text && last.computer == computer) {
            strokes[strokes.lastIndex] = last.copy(text = last.text + text)
        } else {
            strokes.addLast(Stroke.Text(computer, text))
        }
        sendStrokes()
    }

    fun press(computer: Computer, key: Key) {
        strokes.addLast(Stroke.Special(computer, key))
        sendStrokes()
    }

    /** One at a time, to keep the order. */
    private fun sendStrokes() {
        if (typing?.isActive == true) return
        typing = viewModelScope.launch {
            try {
                while (true) {
                    when (val stroke = strokes.removeFirstOrNull() ?: break) {
                        is Stroke.Special -> api(stroke.computer).press(stroke.key)
                        is Stroke.Text -> {
                            val text = stroke.text
                            val end = if (text.length <= 200) text.length else text.offsetByCodePoints(0, minOf(200, text.codePointCount(0, text.length)))
                            if (end < text.length) strokes.addFirst(stroke.copy(text = text.substring(end)))
                            api(stroke.computer).type(text.substring(0, end))
                        }
                    }
                }
            } catch (e: IOException) {
                strokes.clear()
                typingErrors++
                message = errorMessage(e)
            }
        }
    }

    // Mouse

    private val mouseEvents = ArrayDeque<Pair<Computer, MouseEvent>>()
    private var pointing: Job? = null
    private var holding: Job? = null

    /** Movements wait for the previous one to be sent, and are joined meanwhile: the pointer never lags behind. */
    fun mouse(computer: Computer, event: MouseEvent) {
        val last = mouseEvents.lastOrNull()
        if (last != null && last.first == computer && last.second.button == null) {
            mouseEvents[mouseEvents.lastIndex] = computer to event.copy(
                dx = last.second.dx + event.dx, dy = last.second.dy + event.dy,
                wheel = last.second.wheel + event.wheel, hwheel = last.second.hwheel + event.hwheel,
            )
        } else {
            mouseEvents.addLast(computer to event)
        }
        if (pointing?.isActive == true) return
        pointing = viewModelScope.launch {
            try {
                while (true) {
                    val (target, next) = mouseEvents.removeFirstOrNull() ?: break
                    api(target).mouse(next)
                }
            } catch (e: IOException) {
                mouseEvents.clear()
                holding?.cancel()
                message = errorMessage(e)
            }
        }
    }

    /** Presses a button until it's released. The computer releases it by itself if it doesn't hear from the phone. */
    fun hold(computer: Computer, button: MouseButton, pressed: Boolean) {
        holding?.cancel()
        mouse(computer, MouseEvent(button = button, action = if (pressed) ButtonAction.PRESS else ButtonAction.RELEASE))
        if (pressed) {
            holding = viewModelScope.launch {
                while (true) {
                    delay(2000)
                    mouse(computer, MouseEvent())
                }
            }
        }
    }

    // Background

    /** The ones of the computer whose screen is open, null until they're known. */
    var wallpapers by mutableStateOf<Wallpapers?>(null)
        private set
    var changingWallpaper by mutableStateOf(false)
        private set

    fun loadWallpapers(computer: Computer) {
        wallpapers = null
        changeWallpaper(computer) {}
    }

    fun setWallpaper(computer: Computer, wallpaper: Wallpaper) = changeWallpaper(computer) { it.setWallpaper(wallpaper) }

    fun setSlideshow(computer: Computer, enabled: Boolean) = changeWallpaper(computer) { it.setSlideshow(enabled) }

    fun sendWallpaper(computer: Computer, photo: Uri) = changeWallpaper(computer) { api ->
        val jpeg = loadPhoto(photo)
        if (jpeg == null) message = Message(R.string.error_image) else api.sendWallpaper(jpeg)
    }

    private fun changeWallpaper(computer: Computer, change: suspend (Api) -> Unit) {
        if (changingWallpaper) return
        changingWallpaper = true
        viewModelScope.launch {
            try {
                val api = api(computer)
                change(api)
                wallpapers = api.wallpapers()
            } catch (e: IOException) {
                message = errorMessage(e)
            } finally {
                changingWallpaper = false
            }
        }
    }

    /** As JPEG, upright and not larger than a 4K screen needs. */
    private suspend fun loadPhoto(photo: Uri): ByteArray? {
        val context = getApplication<Application>()
        val request = ImageRequest.Builder(context).data(photo).size(3840).scale(Scale.FIT).precision(Precision.INEXACT)
            .allowHardware(false).memoryCachePolicy(CachePolicy.DISABLED).build()
        val loader = ImageLoader(context)
        try {
            val bitmap = (loader.execute(request).drawable as? BitmapDrawable)?.bitmap ?: return null
            return withContext(Dispatchers.Default) {
                ByteArrayOutputStream().also { bitmap.compress(Bitmap.CompressFormat.JPEG, 90, it) }.toByteArray()
            }
        } finally {
            loader.shutdown()
        }
    }

    fun cancelPower(computer: Computer) = request(computer) { it.cancelPower() }
}
