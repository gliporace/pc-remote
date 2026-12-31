package org.pcremote.app

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import java.net.Inet4Address
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume

private const val SERVICE_TYPE = "_pcremote._tcp"

/** Emits the computers found on the local network, for as long as it's collected. */
fun discoverHosts(context: Context): Flow<List<Host>> = callbackFlow {
    val manager = context.getSystemService(NsdManager::class.java)
    if (manager == null) {
        awaitClose()
        return@callbackFlow
    }
    val found = LinkedHashMap<String, Host>()
    // Android can only resolve one service at a time
    val events = Channel<Pair<NsdServiceInfo, Boolean>>(Channel.UNLIMITED)

    val listener = object : NsdManager.DiscoveryListener {
        override fun onServiceFound(info: NsdServiceInfo) {
            events.trySend(info to true)
        }

        override fun onServiceLost(info: NsdServiceInfo) {
            events.trySend(info to false)
        }

        override fun onDiscoveryStarted(type: String) = Unit
        override fun onDiscoveryStopped(type: String) = Unit
        override fun onStartDiscoveryFailed(type: String, error: Int) = Unit
        override fun onStopDiscoveryFailed(type: String, error: Int) = Unit
    }

    launch {
        for ((info, present) in events) {
            if (present) {
                manager.resolve(info)?.let { found[info.serviceName] = it }
            } else {
                found.remove(info.serviceName)
            }
            trySend(found.values.toList())
        }
    }
    // Without discovery the address can still be typed. Stopping one which failed to start throws.
    runCatching { manager.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, listener) }
    awaitClose { runCatching { manager.stopServiceDiscovery(listener) } }
}

@Suppress("DEPRECATION") // the replacement requires Android 14
private suspend fun NsdManager.resolve(info: NsdServiceInfo): Host? = suspendCancellableCoroutine { continuation ->
    resolveService(info, object : NsdManager.ResolveListener {
        override fun onServiceResolved(resolved: NsdServiceInfo) {
            fun text(key: String) = resolved.attributes[key]?.toString(Charsets.UTF_8)
            val name = text("name") ?: info.serviceName
            val address = (resolved.host as? Inet4Address)?.hostAddress
            if (continuation.isActive) continuation.resume(address?.let { Host(name, it, resolved.port, text("id")) })
        }

        override fun onResolveFailed(failed: NsdServiceInfo, error: Int) {
            if (continuation.isActive) continuation.resume(null)
        }
    })
}
