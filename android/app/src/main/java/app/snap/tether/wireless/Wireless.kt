package app.snap.tether.wireless

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import app.snap.tether.store.SessionStore
import app.snap.tether.store.SettingsStore
import app.snap.tether.store.Shot
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.IOException
import java.net.ConnectException
import java.net.HttpURLConnection
import java.net.NoRouteToHostException
import java.net.SocketTimeoutException
import java.net.URL
import java.net.URLEncoder
import java.net.UnknownHostException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** What the Wireless pane and Settings show. */
data class WlState(
    val state: String = "off",          // off | connecting | connected | waiting | error
    val message: String = "Not connected.",
    val host: String = "",
    val port: Int = 8000,
    val kind: String = "",
    val camera: String? = null,
    val received: Int = 0,
    val failed: Int = 0,
    val onDevice: Int = 0,
    val earlier: Int = 0,
    val downloading: Int = 0,
    val clearing: Boolean = false,
    val lastHeard: Long = 0L,
    val log: List<String> = emptyList(),
)

class HttpStatus(val code: Int) : IOException("HTTP $code")

/**
 * TetherGallery over Wi-Fi, as Snap's Mac engine does it (wireless.py): list the
 * device's shots once, then ask for anything newer every quarter second, re-list
 * every 5 s, fetch each new JPEG once it is complete, reconnect when the device drops.
 */
class Wireless(
    private val ctx: Context,
    private val settings: SettingsStore,
    private val store: SessionStore,
    private val scope: CoroutineScope,
) {
    private val _st = MutableStateFlow(WlState())
    val state: StateFlow<WlState> = _st
    private val _arrived = MutableSharedFlow<Shot>(extraBufferCapacity = 64)
    val arrived: SharedFlow<Shot> = _arrived
    private val _notice = MutableSharedFlow<String>(extraBufferCapacity = 8)
    val notice: SharedFlow<String> = _notice

    private val lock = Mutex()
    private var runJob: Job? = null
    private var runId = 0
    private val queue = Channel<String>(Channel.UNLIMITED)

    // per device (kept across drop-outs, cleared for a different device or after "clear")
    private var sessionKey = ""
    private var seen = HashSet<String>()
    private var have = HashSet<String>()          // fetched (or being fetched) this session
    private var earlier = ArrayList<String>()
    private var deviceFiles = ArrayList<String>()
    private var pathFor = HashMap<String, String>()
    private var firstListing = true
    private var tgLast = 0
    private var tgRelist = false
    private var kind = ""
    private val logLines = ArrayList<String>()

    init {
        scope.launch(Dispatchers.IO) { downloader() }
    }

    // ------------------------------------------------------------ commands
    fun connect(address: String) {
        val (host, port) = TgParse.parseAddress(address)
        if (host.isEmpty()) {
            set { it.copy(state = "error", message = "Type the device's address (for example 192.168.8.1:8000).") }
            return
        }
        val typed = if (port != null) "$host:$port" else host
        settings.update {
            it.copy(host = host, port = port ?: (if (host != it.host) 8000 else it.port), portGiven = port != null,
                recent = listOf(typed) + it.recent.filter { r -> r != typed })
        }
        start(host, settings.now.port)
    }

    /** Wireless back on with the device used last time (app start). */
    fun autoConnect() {
        val s = settings.now
        if (s.autoConnect && s.host.isNotEmpty() && runJob == null) start(s.host, s.port)
    }

    fun disconnect() {
        stop()
        set { it.copy(state = "off", message = "Not connected.", camera = null) }
        addLog("Disconnected")
    }

    fun bringInEarlier() {
        scope.launch {
            val n = lock.withLock {
                val list = ArrayList(earlier); earlier.clear()
                list.forEach { queueShot(it) }
                list.size
            }
            addLog("Bringing in $n earlier shots")
            publishCounts()
        }
    }

    /** NEW SESSION: the device's Cmd+U (clear) then what its Cmd+R reload sends. */
    fun clearDevice(after: suspend (Boolean) -> Unit) {
        val st = _st.value
        if (st.state != "connected" || st.clearing) {
            scope.launch { after(false) }
            return
        }
        set { it.copy(clearing = true) }
        addLog("Clearing the device for a new session…")
        scope.launch(Dispatchers.IO) {
            var ok = true
            try {
                http(st.host, st.port, "/cgi-bin/do_commands.py?command=clear", 20_000)
                delay(500)
                http(st.host, st.port, "/cgi-bin/do_commands.py?command=reload", 20_000)
                delay(1000)
            } catch (e: Exception) {
                ok = false
            }
            lock.withLock {
                seen.clear(); have.clear(); earlier.clear(); deviceFiles.clear(); pathFor.clear()
                tgRelist = true
            }
            addLog(if (ok) "The device is clear for a new session (Snap keeps its copies)"
                   else "Clearing the device may not have finished — check its page")
            if (!ok) _notice.tryEmit("Clearing the device may not have finished — check its page.")
            set { it.copy(clearing = false) }
            publishCounts()
            after(ok)
        }
    }

    fun reportLines(): List<String> = synchronized(logLines) { ArrayList(logLines) }

    // ------------------------------------------------------------ connection
    private fun start(host: String, port: Int) {
        stop()
        val id = ++runId
        if (host != sessionKey) {
            sessionKey = host
            seen = HashSet(); have = HashSet(); earlier = ArrayList(); deviceFiles = ArrayList()
            pathFor = HashMap(); firstListing = true
        }
        set { it.copy(state = "connecting", message = "Connecting to $host…", host = host, port = port, camera = null) }
        runJob = scope.launch(Dispatchers.IO) { run(id, host, port) }
    }

    private fun stop() {
        runId++
        runJob?.cancel()
        runJob = null
    }

    private suspend fun run(id: Int, host: String, startPort: Int) {
        var port = startPort
        var attempt = 0
        while (scope.isActive && id == runId) {
            try {
                port = findPort(host, port)
                set { it.copy(port = port) }
                tgSession(id, host, port)              // returns when the device is lost
                attempt = 0
                if (id != runId) return
                set { it.copy(state = "waiting", message = "Lost the device — trying again…", camera = null) }
                addLog("Connection lost — reconnecting")
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                attempt++
                if (id != runId) return
                val (why, short) = explain(e, host, port)
                set {
                    it.copy(state = if (attempt > 1 || it.received > 0) "waiting" else "error", camera = null,
                        message = "$why Trying again every few seconds.")
                }
                if (attempt == 1 || short != lastKind) addLog("Can't reach the device ($short)")
                lastKind = short
            }
            val retry = settings.now.retrySec
            delay((minOf(retry * maxOf(1, attempt), 15.0) * 1000).toLong())
        }
    }

    private var lastKind = ""

    private class NotFound(msg: String) : IOException(msg)

    /** The port the device answers on: a port typed with the address as it is; otherwise
     *  the last one that worked, then the usual ones. */
    private fun findPort(host: String, port: Int): Int {
        val cands = if (settings.now.portGiven) listOf(port) else (listOf(port) + COMMON_PORTS).distinct()
        val notes = ArrayList<String>()
        for (p in cands) {
            try {
                val body = String(http(host, p, "/", 4000), Charsets.UTF_8)
                when {
                    TgParse.looksLikeTetherGallery(body) -> {
                        if (p != port || kind != "TetherGallery") addLog("Found TetherGallery on port $p")
                        kind = "TetherGallery"
                        if (p != settings.now.port) settings.update { it.copy(port = p) }
                        return p
                    }
                    TgParse.looksLikeInstaTether(body) ->
                        notes.add("port $p: an InstaTether device (Snap for Android works with TetherGallery)")
                    else -> notes.add("port $p: a different web page")
                }
            } catch (e: Exception) {
                val (_, short) = explain(e, host, p)
                notes.add("port $p: $short")
                if (short in listOf("name not found", "no route", "no network", "timed out")) break
            }
        }
        notes.forEach { addLog(it) }
        throw NotFound(notes.firstOrNull { "InstaTether" in it }?.substringAfter(": ")?.let { "This is $it." }
            ?: "No TetherGallery at $host (${notes.joinToString("; ")}).")
    }

    private suspend fun tgSession(id: Int, host: String, port: Int) {
        val items = TgParse.parseItems(String(http(host, port, "/cgi-bin/get_images.py", 10_000), Charsets.UTF_8))
        lock.withLock {
            applyList(items, reconnected = true)
            tgLast = items.keys.maxOrNull() ?: 0
            tgRelist = false
        }
        heard()
        set { it.copy(state = "connected", kind = "TetherGallery", message = "Connected to $host (TetherGallery).") }
        addLog("Connected (TetherGallery) — ${items.size} shots on the device")
        publishCounts()
        var fails = 0
        var tList = System.currentTimeMillis()
        var tCam = 0L
        while (id == runId) {
            val now = System.currentTimeMillis()
            try {
                if (now - tCam >= 3000) {
                    tCam = now
                    var cam: String? = String(http(host, port, "/cgi-bin/do_commands.py?command=camera", 5000), Charsets.UTF_8)
                        .trim().replace(Regex("<[^>]+>"), "")
                    if (cam.isNullOrEmpty() || cam == "nocamera") cam = null else cam = cam.take(40)
                    if (cam != _st.value.camera) {
                        set { it.copy(camera = cam) }
                        addLog(if (cam != null) "Camera: $cam" else "No camera on the device")
                    }
                }
                if (now - tList >= 5000 || tgRelist) {
                    tList = now
                    val all = TgParse.parseItems(String(http(host, port, "/cgi-bin/get_images.py", 10_000), Charsets.UTF_8))
                    lock.withLock {
                        if (tgRelist) {                    // after "clear": numbering starts over
                            tgRelist = false
                            tgLast = all.keys.maxOrNull() ?: 0
                        }
                        applyList(all, reconnected = false)
                    }
                    publishCounts()
                }
                val body = String(http(host, port, "/cgi-bin/get_images.py?id=$tgLast", 10_000), Charsets.UTF_8)
                fails = 0
                heard()
                val new = TgParse.parseItems(body).filterKeys { it > tgLast }
                if (new.isEmpty()) {
                    delay((settings.now.pollSec * 1000).toLong())
                    continue
                }
                lock.withLock {
                    for (i in new.keys.sorted()) {
                        val it = new.getValue(i)
                        pathFor[it.name] = it.path
                        if (it.name !in deviceFiles) deviceFiles.add(it.name)
                        seen.add(it.name)
                        queueShot(it.name)
                    }
                    tgLast = new.keys.max()
                }
                publishCounts()
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                if (++fails >= 4) return
                delay(800)
            }
        }
    }

    /** A full list from the device. First time with this device: what's already there is
     *  offered (Settings: offer / bring in all / leave); after a drop-out: shots taken
     *  meanwhile come in. */
    private fun applyList(items: Map<Int, TgItem>, reconnected: Boolean) {
        val files = items.keys.sorted().map { items.getValue(it).name }
        for (it in items.values) pathFor[it.name] = it.path
        deviceFiles = ArrayList(files)
        if (firstListing) {
            firstListing = false
            val old = files.filter { TgParse.isJpeg(it) && it !in seen && it !in have }
            seen.addAll(files)
            when (settings.now.earlier) {
                "all" -> {
                    earlier.clear()
                    old.forEach { queueShot(it) }
                    if (old.isNotEmpty()) addLog("Bringing in the ${old.size} shots already on the device")
                }
                "none" -> earlier.clear()
                else -> { earlier.clear(); earlier.addAll(old) }
            }
        } else {
            val missed = files.filter { it !in seen }
            // after a drop-out: shots taken meanwhile; otherwise just a shot the full list saw first
            if (missed.isNotEmpty() && reconnected) addLog(
                if (missed.size == 1) "1 shot taken while disconnected — bringing it in"
                else "${missed.size} shots taken while disconnected — bringing them in")
            missed.forEach { seen.add(it); queueShot(it) }
        }
    }

    private fun queueShot(name: String) {
        if (!TgParse.isJpeg(name) || name in have) return
        have.add(name)
        pending++
        queue.trySend(name)
    }

    @Volatile private var pending = 0

    // ------------------------------------------------------------ downloading
    private suspend fun downloader() {
        for (name in queue) {
            val st = _st.value
            var data: ByteArray? = null
            val t0 = System.currentTimeMillis()
            // the device lists a shot as soon as its file appears: wait for the whole JPEG
            while (System.currentTimeMillis() - t0 < 30_000) {
                try {
                    val path = lock.withLock { pathFor[name] } ?: "images/$name"
                    val enc = path.trimStart('/').split('/').joinToString("/") { URLEncoder.encode(it, "UTF-8").replace("+", "%20") }
                    val b = http(_st.value.host.ifEmpty { st.host }, _st.value.port, "/$enc", 20_000)
                    if (TgParse.isCompleteJpeg(b)) { data = b; break }
                } catch (e: Exception) { /* try again */ }
                if (runJob == null) break
                delay(400)
            }
            pending = maxOf(0, pending - 1)
            if (data == null) {
                lock.withLock { have.remove(name); seen.remove(name) }      // tried again on the next reconnect
                set { it.copy(failed = it.failed + 1) }
                addLog("A shot couldn't be fetched from the device (it will be tried again on reconnect)")
                publishCounts()
                continue
            }
            try {
                val shot = store.save(data, name)
                set { it.copy(received = it.received + 1) }
                publishCounts()
                _arrived.tryEmit(shot)
            } catch (e: Exception) {
                set { it.copy(failed = it.failed + 1) }
                addLog("A shot couldn't be saved on the tablet (${e.javaClass.simpleName})")
                _notice.tryEmit("A shot couldn't be saved on the tablet. Is it full?")
                publishCounts()
            }
        }
    }

    // ------------------------------------------------------------ plumbing
    private fun publishCounts() {
        scope.launch {
            val (onDev, earl) = lock.withLock { deviceFiles.size to earlier.size }
            set { it.copy(onDevice = onDev, earlier = earl, downloading = pending) }
        }
    }

    private fun heard() = set { it.copy(lastHeard = System.currentTimeMillis()) }

    private inline fun set(f: (WlState) -> WlState) {
        synchronized(_st) { _st.value = f(_st.value) }
    }

    private fun addLog(text: String) {
        val line = SimpleDateFormat("HH:mm:ss", Locale.US).format(Date()) + "  " + scrubNames(text)
        synchronized(logLines) {
            logLines.add(line)
            while (logLines.size > 200) logLines.removeAt(0)
        }
        set { it.copy(log = reportLines().takeLast(40)) }
    }

    private fun scrubNames(t: String) = FILE_RE.replace(t, "[file name]")

    /** The Wi-Fi network (the device's), even when Android prefers another for internet. */
    private fun wifi(): Network? {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return null
        @Suppress("DEPRECATION")
        return cm.allNetworks.firstOrNull { n ->
            cm.getNetworkCapabilities(n)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
        }
    }

    fun http(host: String, port: Int, path: String, timeoutMs: Int): ByteArray {
        val url = URL("http://${if (host.contains(':')) "[$host]" else host}:$port$path")
        val net = wifi()
        return try {
            get(url, net, timeoutMs)
        } catch (e: HttpStatus) {
            throw e
        } catch (e: IOException) {
            if (net == null) throw e
            get(url, null, timeoutMs)                 // e.g. an emulator or Ethernet: the default route
        }
    }

    private fun get(url: URL, net: Network?, timeoutMs: Int): ByteArray {
        val c = (if (net != null) net.openConnection(url) else url.openConnection()) as HttpURLConnection
        c.connectTimeout = minOf(timeoutMs, 5000)
        c.readTimeout = timeoutMs
        c.useCaches = false
        c.setRequestProperty("User-Agent", "Snap-Android/1 (TetherGallery)")
        try {
            val code = c.responseCode
            if (code >= 400) throw HttpStatus(code)
            return c.inputStream.use { it.readBytes() }
        } finally {
            c.disconnect()
        }
    }

    private fun explain(e: Exception, host: String, port: Int): Pair<String, String> = when (e) {
        is NotFound -> (e.message ?: "No TetherGallery there.") to "not TetherGallery"
        is HttpStatus -> "The device answered with an error (HTTP ${e.code})." to "HTTP ${e.code}"
        is UnknownHostException -> "Can't find $host. Is the tablet on the device's Wi-Fi?" to "name not found"
        is NoRouteToHostException -> "Can't reach $host. Is the tablet on the device's Wi-Fi?" to "no route"
        is ConnectException -> "$host doesn't answer on port $port. Is the device on?" to "refused"
        is SocketTimeoutException -> "$host doesn't answer. Is the tablet on the device's Wi-Fi?" to "timed out"
        else -> "Can't reach the device (${e.javaClass.simpleName})." to (e.javaClass.simpleName ?: "error")
    }

    companion object {
        val COMMON_PORTS = listOf(8000, 80, 5000, 8080, 8888, 3000)
        private val FILE_RE = Regex("[^\\s/\\\\'\"]+\\.(?:jpe?g|nef|nrw|cr2|cr3|arw|dng|tiff?|png|heic|mov|mp4)\\b",
            RegexOption.IGNORE_CASE)
    }
}
