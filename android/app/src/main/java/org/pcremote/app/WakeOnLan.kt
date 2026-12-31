package org.pcremote.app

import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** What is needed to turn on a computer. */
data class WakeAddress(val mac: String, val broadcast: String)

/** Six 0xFF bytes, then 16 times the address of the network card. */
fun magicPacket(mac: String): ByteArray {
    val address = mac.replace(":", "").fromHex()
    require(address.size == 6)
    return ByteArray(6) { -1 } + ByteArray(16 * 6) { address[it % 6] }
}

/** The computer can't answer: whether it worked is only known when it's on. */
suspend fun wake(address: WakeAddress, port: Int = 9) = withContext(Dispatchers.IO) {
    val packet = magicPacket(address.mac)
    var sent = false
    var error: IOException? = null
    DatagramSocket().use { socket ->
        socket.broadcast = true
        for (destination in setOf(address.broadcast, "255.255.255.255")) {
            try {
                socket.send(DatagramPacket(packet, packet.size, InetAddress.getByName(destination), port))
                sent = true
            } catch (e: IOException) {
                error = e
            }
        }
    }
    if (!sent) throw error!!
}

/** Whether something answers at this address, even without PC Remote. */
suspend fun answersPing(address: String): Boolean = withContext(Dispatchers.IO) {
    try {
        InetAddress.getByName(address).isReachable(1500)
    } catch (e: IOException) {
        false
    }
}
