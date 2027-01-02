package org.pcremote.app

import android.annotation.SuppressLint
import java.io.IOException
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONException
import org.json.JSONObject

const val DEFAULT_PORT = 8770

/** Where a computer is. The fingerprint of its certificate is known when it was found by discovery. */
data class Host(val name: String, val address: String, val port: Int, val fingerprint: String? = null)

/** A computer this phone is paired with, identified by its certificate. The label is chosen by the user. */
data class Computer(
    val fingerprint: String,
    val name: String,
    val label: String,
    val address: String,
    val port: Int,
    val token: String,
    val wake: WakeAddress? = null, // null if it can't be turned on from the phone
)

data class RemoteApp(val id: String, val name: String)

enum class PowerAction { SHUTDOWN, RESTART, SUSPEND }

data class Pending(val action: PowerAction, val remaining: Int)

data class Usage(val used: Long, val total: Long)

/** Null values aren't known. */
data class SystemState(
    val cpu: Int?,
    val temperature: Int?,
    val memory: Usage,
    val disks: List<Pair<String, Usage>>,
    val uptime: Long,
)

data class Update(val name: String, val version: String, val type: String)

enum class JobState { RUNNING, DONE, FAILED }

/** The operation in progress or the last one. */
data class Job(val upgrade: Boolean, val state: JobState, val phase: String, val percent: Int, val error: String?)

data class Updates(
    val allowed: Boolean,
    val checking: Boolean,
    val items: List<Update>?,
    val job: Job?,
    val restartNeeded: Boolean,
)

data class ComputerState(
    val apps: List<RemoteApp> = emptyList(),
    val power: List<PowerAction> = emptyList(),
    val pending: Pending? = null,
    val system: SystemState? = null, // also missing in version 1 of the service
    val updates: Updates? = null,
    val wake: WakeAddress? = null,
    // Whether they're allowed, null if the computer can't do it
    val keyboard: Boolean? = null,
    val mouse: Boolean? = null,
    val wallpaper: Boolean? = null,
)

enum class WallpaperKind { PREVIOUS, PHOTO, USER, SYSTEM }

data class Wallpaper(val id: String, val kind: WallpaperKind, val name: String)

/** The slideshow is null if the computer doesn't have it. */
data class Wallpapers(val items: List<Wallpaper>, val current: String?, val slideshow: Boolean?)

/** Keys which don't correspond to a character. */
enum class Key { LEFT, RIGHT, UP, DOWN, HOME, END }

enum class MouseButton { LEFT, MIDDLE, RIGHT }

enum class ButtonAction { CLICK, PRESS, RELEASE }

/** Done in this order. The wheel is positive up and right. */
data class MouseEvent(
    val dx: Int = 0,
    val dy: Int = 0,
    val wheel: Int = 0,
    val hwheel: Int = 0,
    val button: MouseButton? = null,
    val action: ButtonAction = ButtonAction.CLICK,
)

const val BACKSPACE = "\b"
const val TAB = "\t"
const val ENTER = "\n"
const val ESCAPE = "\u001b"
const val DELETE = "\u007f"

/** What to type to turn a text into another, when the cursor is at its end. */
fun keystrokes(old: String, new: String): String {
    val same = old.commonPrefixWith(new).length // never splits an emoji
    return BACKSPACE.repeat(old.codePointCount(same, old.length)) + new.substring(same)
}

/** An error reported by the computer, see server.py. */
class ApiException(val code: String) : IOException(code)

fun ByteArray.toHex() = joinToString("") { "%02x".format(it) }

fun String.fromHex(): ByteArray {
    if (length % 2 != 0) throw ApiException("insecure")
    return ByteArray(length / 2) {
        substring(it * 2, it * 2 + 2).toIntOrNull(16)?.toByte() ?: throw ApiException("insecure")
    }
}

private fun sha256(vararg parts: ByteArray): ByteArray =
    MessageDigest.getInstance("SHA-256").apply { parts.forEach(::update) }.digest()

/**
 * The certificates are self-signed: instead of an authority, trust the one which has the right
 * fingerprint. Without an expected one (only while pairing) remember the first and stick to it.
 */
@SuppressLint("CustomX509TrustManager")
private class PinnedCertificate(@Volatile var fingerprint: String?) : X509TrustManager {
    override fun checkServerTrusted(chain: Array<out X509Certificate>, authType: String) {
        val actual = sha256(chain[0].encoded).toHex()
        synchronized(this) {
            if (fingerprint == null) fingerprint = actual
            if (fingerprint != actual) throw CertificateException("unexpected certificate")
        }
    }

    override fun checkClientTrusted(chain: Array<out X509Certificate>, authType: String) = throw CertificateException()

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}

/** Talks to a computer. Without a token, it can only pair. */
class Api(val address: String, val port: Int, fingerprint: String?, private val token: String? = null) {
    constructor(computer: Computer) : this(computer.address, computer.port, computer.fingerprint, computer.token)

    companion object {
        private val JSON = "application/json".toMediaType()

        /** See Pairing in server.py. Throws if the numbers don't match the commitment. */
        fun pairingCode(fingerprint: String, commitment: String, phoneNonce: ByteArray, nonce: ByteArray): String {
            val certificate = fingerprint.fromHex()
            if (nonce.size != 32 || sha256("pc-remote commit".toByteArray(), certificate, nonce).toHex() != commitment) {
                throw ApiException("insecure")
            }
            val digest = sha256("pc-remote code".toByteArray(), certificate, phoneNonce, nonce)
            return java.math.BigInteger(1, digest).mod(java.math.BigInteger.valueOf(1_000_000)).toString().padStart(6, '0')
        }
    }

    private val certificate = PinnedCertificate(fingerprint)

    val client: OkHttpClient = OkHttpClient.Builder()
        .sslSocketFactory(
            SSLContext.getInstance("TLS").apply { init(null, arrayOf(certificate), null) }.socketFactory, certificate,
        )
        .hostnameVerifier { _, _ -> true } // the fingerprint already tells which computer it is
        .addInterceptor { chain ->
            val request = chain.request().newBuilder()
            token?.let { request.header("Authorization", "Bearer $it") }
            chain.proceed(request.build())
        }
        .connectTimeout(3, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .build()

    private fun url(path: String): HttpUrl.Builder =
        HttpUrl.Builder().scheme("https").host(address).port(port).addPathSegments("api/$path")

    fun iconUrl(app: RemoteApp) = url("icon").addQueryParameter("id", app.id).build().toString()

    /** Never sends twice by itself: the text would be typed twice. */
    private val onceClient by lazy { client.newBuilder().retryOnConnectionFailure(false).build() }

    private suspend fun execute(request: Request, client: OkHttpClient = this.client): JSONObject = withContext(Dispatchers.IO) {
        client.newCall(request).execute().use { response ->
            val json = try {
                JSONObject(response.body?.string().orEmpty())
            } catch (e: JSONException) {
                throw ApiException("not_pc_remote")
            }
            if (!response.isSuccessful) throw ApiException(json.optString("error", "internal"))
            json
        }
    }

    private suspend fun get(path: String) = execute(Request.Builder().url(url(path).build()).build())

    private suspend fun post(path: String, vararg body: Pair<String, Any>) =
        execute(postRequest(path, *body))

    private fun postRequest(path: String, vararg body: Pair<String, Any>) =
        Request.Builder().url(url(path).build()).post(JSONObject(body.toMap()).toString().toRequestBody(JSON)).build()

    /**
     * Pairs with the computer. Calls onCode with the code to compare, then waits for the answer
     * given on the computer. Returns the fingerprint, the name and the token.
     */
    suspend fun pair(device: String, onCode: (String) -> Unit): Triple<String, String, String> {
        val info = get("info")
        if (info.optString("app") != "pc-remote") throw ApiException("not_pc_remote")
        val start = post("pair/start", "device" to device)
        val session = start.getString("session")
        val phoneNonce = ByteArray(32).also { SecureRandom().nextBytes(it) }
        val nonce = post("pair/exchange", "session" to session, "nonce" to phoneNonce.toHex()).getString("nonce").fromHex()
        val fingerprint = certificate.fingerprint ?: throw ApiException("insecure")
        onCode(pairingCode(fingerprint, start.getString("commitment"), phoneNonce, nonce))
        while (true) {
            val result = post("pair/result", "session" to session)
            when (result.getString("status")) {
                "accepted" -> return Triple(fingerprint, info.getString("name"), result.getString("token"))
                "rejected" -> throw ApiException("rejected")
            }
            kotlinx.coroutines.delay(700)
        }
    }

    suspend fun state(): ComputerState {
        val json = get("state")
        fun action(name: String) = PowerAction.entries.find { it.name.equals(name, ignoreCase = true) }
        val apps = json.getJSONArray("apps")
        val power = json.getJSONArray("power")
        return ComputerState(
            apps = List(apps.length()) { apps.getJSONObject(it).run { RemoteApp(getString("id"), getString("name")) } },
            power = List(power.length()) { action(power.getString(it)) }.filterNotNull(),
            pending = json.optJSONObject("pending")?.let { pending ->
                action(pending.getString("action"))?.let { Pending(it, pending.getInt("remaining")) }
            },
            system = json.optJSONObject("system")?.let(::parseSystem),
            updates = json.optJSONObject("updates")?.let(::parseUpdates),
            wake = json.optJSONObject("wake")?.run { WakeAddress(getString("mac"), getString("broadcast")) },
            keyboard = if (json.isNull("keyboard")) null else json.getBoolean("keyboard"),
            mouse = if (json.isNull("mouse")) null else json.getBoolean("mouse"),
            wallpaper = if (json.isNull("wallpaper")) null else json.getBoolean("wallpaper"),
        )
    }

    private fun parseSystem(json: JSONObject): SystemState {
        fun usage(it: JSONObject) = Usage(it.getLong("used"), it.getLong("total"))
        fun number(name: String) = if (json.isNull(name)) null else json.getInt(name)
        val disks = json.getJSONArray("disks")
        return SystemState(
            cpu = number("cpu"),
            temperature = number("temperature"),
            memory = usage(json.getJSONObject("memory")),
            disks = List(disks.length()) { i -> disks.getJSONObject(i).let { it.getString("path") to usage(it) } },
            uptime = json.getLong("uptime"),
        )
    }

    private fun parseUpdates(json: JSONObject) = Updates(
        allowed = json.getBoolean("allowed"),
        checking = json.getBoolean("checking"),
        items = json.optJSONArray("items")?.let { items ->
            List(items.length()) {
                items.getJSONObject(it).run { Update(getString("name"), getString("version"), getString("type")) }
            }
        },
        job = json.optJSONObject("job")?.run {
            Job(
                upgrade = getString("kind") == "upgrade",
                state = when (getString("state")) {
                    "running" -> JobState.RUNNING
                    "done" -> JobState.DONE
                    else -> JobState.FAILED
                },
                phase = getString("phase"),
                percent = getInt("percent"),
                error = if (isNull("error")) null else getString("error"),
            )
        },
        restartNeeded = json.getBoolean("restart_needed"),
    )

    suspend fun launch(app: RemoteApp) {
        post("launch", "id" to app.id)
    }

    suspend fun power(action: PowerAction) {
        post("power", "action" to action.name.lowercase())
    }

    /** Looks for updates, or installs them. */
    suspend fun update(upgrade: Boolean) {
        post("updates", "action" to if (upgrade) "upgrade" else "refresh")
    }

    suspend fun type(text: String) {
        execute(postRequest("keyboard", "text" to text), onceClient)
    }

    suspend fun mouse(event: MouseEvent) {
        val body = mutableListOf<Pair<String, Any>>(
            "dx" to event.dx.coerceIn(-10000, 10000), "dy" to event.dy.coerceIn(-10000, 10000),
            "wheel" to event.wheel.coerceIn(-50, 50), "hwheel" to event.hwheel.coerceIn(-50, 50),
        )
        if (event.button != null) {
            body += "button" to event.button.name.lowercase()
            body += "action" to event.action.name.lowercase()
        }
        execute(postRequest("mouse", *body.toTypedArray()), onceClient)
    }

    suspend fun press(key: Key) {
        execute(postRequest("keyboard", "key" to key.name.lowercase()), onceClient)
    }

    suspend fun wallpapers(): Wallpapers {
        val json = get("wallpapers")
        val items = json.getJSONArray("items")
        return Wallpapers(
            List(items.length()) { i ->
                items.getJSONObject(i).run {
                    val kind = WallpaperKind.entries.find { it.name.equals(getString("kind"), ignoreCase = true) }
                    Wallpaper(getString("id"), kind ?: WallpaperKind.SYSTEM, getString("name"))
                }
            },
            if (json.isNull("current")) null else json.getString("current"),
            if (json.isNull("slideshow")) null else json.getBoolean("slideshow"),
        )
    }

    fun thumbnailUrl(wallpaper: Wallpaper) =
        url("wallpaper/thumbnail").addQueryParameter("id", wallpaper.id).build().toString()

    suspend fun setWallpaper(wallpaper: Wallpaper) {
        post("wallpaper", "id" to wallpaper.id)
    }

    suspend fun setSlideshow(enabled: Boolean) {
        post("wallpaper", "slideshow" to enabled)
    }

    suspend fun sendWallpaper(jpeg: ByteArray) {
        execute(Request.Builder().url(url("wallpaper/image").build()).post(jpeg.toRequestBody("image/jpeg".toMediaType())).build())
    }

    suspend fun cancelPower() {
        post("power/cancel")
    }
}
