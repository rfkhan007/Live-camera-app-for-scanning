package pk.sdco.cameralink

import android.content.Context
import android.os.SystemClock
import java.net.Inet4Address
import java.net.NetworkInterface
import java.security.SecureRandom
import java.util.concurrent.LinkedBlockingDeque
import java.util.concurrent.atomic.AtomicInteger

const val COPYRIGHT = "Copyrights: Arif SDCO SDC Bannu"
const val DEFAULT_PORT = 8765
const val DISCOVERY_PORT = 45454

/** The 6-digit code the computer must send with every request. */
object PairCode {
    private const val PREFS = "camera_link"
    private const val KEY = "pair_code"

    @Volatile
    private var cached: String? = null

    fun get(ctx: Context): String {
        cached?.let { return it }
        val saved = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY, null)
        return saved?.also { cached = it } ?: regenerate(ctx)
    }

    fun regenerate(ctx: Context): String {
        val code = (SecureRandom().nextInt(900_000) + 100_000).toString()
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY, code).apply()
        cached = code
        LinkState.reset()
        return code
    }

    fun pretty(code: String) = if (code.length == 6) code.substring(0, 3) + " " + code.substring(3) else code
}

/** Who is connected, as seen from incoming requests. */
object LinkState {
    @Volatile var clientName: String? = null
    @Volatile var lastSeen: Long = 0L
    val sentCount = AtomicInteger(0)

    fun touch(name: String?) {
        lastSeen = SystemClock.elapsedRealtime()
        if (!name.isNullOrBlank()) clientName = name
    }

    fun isConnected() = lastSeen != 0L && SystemClock.elapsedRealtime() - lastSeen < 4_000

    fun reset() {
        lastSeen = 0L
        clientName = null
    }
}

/** Photos taken with the phone's shutter, waiting for the computer to collect them. */
object PendingQueue {
    private val queue = LinkedBlockingDeque<ByteArray>()
    private const val MAX = 40

    fun add(jpg: ByteArray) {
        while (queue.size >= MAX) queue.pollFirst()
        queue.offerLast(jpg)
    }

    fun poll(): ByteArray? = queue.pollFirst()
    fun putBack(jpg: ByteArray) = queue.offerFirst(jpg)
    val size: Int get() = queue.size
}

/** Latest preview frame (JPEG) shared with every live-view viewer. */
object FrameHub {
    private val lock = Object()
    private var frame: ByteArray? = null
    private var seq = 0L
    val viewers = AtomicInteger(0)

    fun publish(jpg: ByteArray) = synchronized(lock) {
        frame = jpg
        seq++
        lock.notifyAll()
    }

    /** Waits for a frame newer than [after]; null on timeout. */
    fun next(after: Long, timeoutMs: Long): Pair<Long, ByteArray>? {
        synchronized(lock) {
            val end = SystemClock.elapsedRealtime() + timeoutMs
            while (seq <= after || frame == null) {
                val left = end - SystemClock.elapsedRealtime()
                if (left <= 0) return null
                lock.wait(left)
            }
            return seq to frame!!
        }
    }
}

object NetUtil {
    /** The phone's IPv4 address on Wi-Fi (or its own hotspot). */
    fun localIp(): String? {
        val interfaces = try {
            NetworkInterface.getNetworkInterfaces()?.toList() ?: emptyList()
        } catch (e: Exception) {
            emptyList()
        }
        var fallback: String? = null
        for (ni in interfaces) {
            try {
                if (!ni.isUp || ni.isLoopback) continue
            } catch (e: Exception) {
                continue
            }
            for (addr in ni.inetAddresses.toList()) {
                if (addr !is Inet4Address || !addr.isSiteLocalAddress) continue
                val ip = addr.hostAddress ?: continue
                val name = ni.name.lowercase()
                if (name.startsWith("wlan") || name.startsWith("swlan") || name.startsWith("ap")) return ip
                if (fallback == null && !name.startsWith("rmnet") && !name.startsWith("ccmni")) fallback = ip
            }
        }
        return fallback
    }
}

/** What the server needs from the camera screen. */
interface CameraBridge {
    fun captureBlocking(timeoutMs: Long): ByteArray?
    fun setFlash(mode: String)
    fun toggleLens()
}
