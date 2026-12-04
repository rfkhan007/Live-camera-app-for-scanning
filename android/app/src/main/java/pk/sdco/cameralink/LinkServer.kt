package pk.sdco.cameralink

import android.content.Context
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.provider.Settings
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.Executors
import kotlin.concurrent.thread

/**
 * Tiny HTTP server + UDP discovery responder.
 *
 *   GET /pair      -> {"name": "..."}        (checks the pairing code)
 *   GET /stream    -> MJPEG live view
 *   GET /capture   -> full-resolution JPEG taken now
 *   GET /pending   -> next photo taken with the phone's shutter (204 if none)
 *   GET /control   -> ?flash=off|auto|on  or  ?lens=toggle
 *
 * Every request must carry ?code=XXXXXX (or the X-Pair-Code header).
 */
class LinkServer(private val context: Context) {

    @Volatile var bridge: CameraBridge? = null
    @Volatile var port: Int = DEFAULT_PORT
        private set

    @Volatile private var running = false
    private var serverSocket: ServerSocket? = null
    private var udpSocket: DatagramSocket? = null
    private val pool = Executors.newCachedThreadPool()

    fun start() {
        if (running) return
        running = true
        thread(name = "link-http", isDaemon = true) { runHttp() }
        thread(name = "link-udp", isDaemon = true) { runUdp() }
    }

    fun stop() {
        running = false
        try { serverSocket?.close() } catch (_: IOException) {}
        try { udpSocket?.close() } catch (_: Exception) {}
    }

    fun deviceName(): String {
        val name = try {
            Settings.Global.getString(context.contentResolver, Settings.Global.DEVICE_NAME)
        } catch (e: Exception) {
            null
        }
        val result = if (name.isNullOrBlank()) "${Build.MANUFACTURER} ${Build.MODEL}" else name
        return result.replace("|", " ").trim()
    }

    // ---------------------------------------------------------------- HTTP
    private fun runHttp() {
        while (running) {
            var bound: ServerSocket? = null
            for (candidate in DEFAULT_PORT..DEFAULT_PORT + 10) {
                try {
                    bound = ServerSocket().apply {
                        reuseAddress = true
                        bind(InetSocketAddress(candidate))
                    }
                    port = candidate
                    break
                } catch (e: IOException) {
                    // port busy, try the next one
                }
            }
            if (bound == null) {
                Thread.sleep(2000)
                continue
            }
            serverSocket = bound
            try {
                while (running) {
                    val socket = bound.accept()
                    pool.execute { handle(socket) }
                }
            } catch (e: IOException) {
                // socket closed or network changed; loop and rebind
            } finally {
                try { bound.close() } catch (_: IOException) {}
            }
            if (running) Thread.sleep(500)
        }
    }

    private fun readLine(input: InputStream): String? {
        val buf = ByteArrayOutputStream()
        while (true) {
            val b = input.read()
            if (b == -1) return if (buf.size() == 0) null else buf.toString("UTF-8")
            if (b == '\n'.code) break
            if (b != '\r'.code) buf.write(b)
            if (buf.size() > 8192) return null
        }
        return buf.toString("UTF-8")
    }

    private fun handle(socket: Socket) {
        socket.use { s ->
            try {
                s.soTimeout = 20_000
                s.tcpNoDelay = true
                val input = BufferedInputStream(s.getInputStream())
                val requestLine = readLine(input) ?: return
                val headers = HashMap<String, String>()
                while (true) {
                    val line = readLine(input) ?: break
                    if (line.isEmpty()) break
                    val i = line.indexOf(':')
                    if (i > 0) headers[line.substring(0, i).trim().lowercase()] = line.substring(i + 1).trim()
                }
                val parts = requestLine.split(" ")
                if (parts.size < 2) return
                val uri = Uri.parse("http://phone" + parts[1])
                val path = uri.path ?: "/"
                val out = BufferedOutputStream(s.getOutputStream(), 64 * 1024)

                val code = uri.getQueryParameter("code") ?: headers["x-pair-code"]
                if (code != PairCode.get(context)) {
                    respond(out, 403, "text/plain", "Wrong pairing code".toByteArray())
                    return
                }
                LinkState.touch(headers["x-client-name"])

                when (path) {
                    "/pair" -> {
                        val json = JSONObject()
                            .put("name", deviceName())
                            .put("app", "SDCO Camera Link")
                            .put("version", 1)
                        respond(out, 200, "application/json", json.toString().toByteArray())
                    }
                    "/capture" -> {
                        val jpg = bridge?.captureBlocking(25_000)
                        if (jpg == null) {
                            respond(out, 503, "text/plain", "Camera not ready - open the app".toByteArray())
                        } else {
                            respond(out, 200, "image/jpeg", jpg)
                            LinkState.sentCount.incrementAndGet()
                        }
                    }
                    "/pending" -> {
                        val jpg = PendingQueue.poll()
                        if (jpg == null) {
                            respond(out, 204, "text/plain", ByteArray(0))
                        } else {
                            try {
                                respond(out, 200, "image/jpeg", jpg)
                                LinkState.sentCount.incrementAndGet()
                            } catch (e: IOException) {
                                PendingQueue.putBack(jpg)
                                throw e
                            }
                        }
                    }
                    "/control" -> {
                        uri.getQueryParameter("flash")?.let { bridge?.setFlash(it) }
                        if (uri.getQueryParameter("lens") == "toggle") bridge?.toggleLens()
                        respond(out, 200, "text/plain", "ok".toByteArray())
                    }
                    "/stream" -> stream(out)
                    else -> respond(out, 404, "text/plain", "Not found".toByteArray())
                }
            } catch (e: Exception) {
                // client went away; nothing to do
            }
        }
    }

    private fun respond(out: OutputStream, status: Int, type: String, body: ByteArray) {
        val reason = when (status) {
            200 -> "OK"
            204 -> "No Content"
            403 -> "Forbidden"
            404 -> "Not Found"
            else -> "Service Unavailable"
        }
        val head = "HTTP/1.1 $status $reason\r\n" +
            "Content-Type: $type\r\n" +
            "Content-Length: ${body.size}\r\n" +
            "Cache-Control: no-store\r\n" +
            "Connection: close\r\n\r\n"
        out.write(head.toByteArray())
        out.write(body)
        out.flush()
    }

    private fun stream(out: OutputStream) {
        out.write(
            ("HTTP/1.1 200 OK\r\n" +
                "Content-Type: multipart/x-mixed-replace; boundary=frame\r\n" +
                "Cache-Control: no-store\r\n" +
                "Connection: close\r\n\r\n").toByteArray()
        )
        out.flush()
        FrameHub.viewers.incrementAndGet()
        try {
            var seq = -1L
            while (running) {
                val next = FrameHub.next(seq, 2_000) ?: continue
                seq = next.first
                val jpg = next.second
                out.write("--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${jpg.size}\r\n\r\n".toByteArray())
                out.write(jpg)
                out.write("\r\n".toByteArray())
                out.flush()
                LinkState.touch(null)
            }
        } finally {
            FrameHub.viewers.decrementAndGet()
        }
    }

    // ----------------------------------------------------------- discovery
    private fun runUdp() {
        val wifi = context.applicationContext.getSystemService(WifiManager::class.java)
        val lock = try {
            wifi?.createMulticastLock("camera-link")?.apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (e: Exception) {
            null
        }
        try {
            while (running) {
                try {
                    DatagramSocket(null as java.net.SocketAddress?).use { sock ->
                        sock.reuseAddress = true
                        sock.broadcast = true
                        sock.bind(InetSocketAddress(DISCOVERY_PORT))
                        udpSocket = sock
                        val buf = ByteArray(512)
                        while (running) {
                            val packet = DatagramPacket(buf, buf.size)
                            sock.receive(packet)
                            val msg = String(packet.data, 0, packet.length, Charsets.UTF_8)
                            if (msg.startsWith("SDCO_DISCOVER")) {
                                val reply = "SDCO_HERE|${deviceName()}|$port".toByteArray()
                                sock.send(DatagramPacket(reply, reply.size, packet.address, packet.port))
                            }
                        }
                    }
                } catch (e: Exception) {
                    if (running) Thread.sleep(1000)
                }
            }
        } finally {
            try { lock?.release() } catch (_: Exception) {}
        }
    }
}
