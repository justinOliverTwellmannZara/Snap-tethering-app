package app.snap.tether.camera

import android.app.Application
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import androidx.core.content.ContextCompat
import app.snap.tether.store.CardRef
import app.snap.tether.store.SessionStore
import app.snap.tether.store.SettingsStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.selects.select
import kotlinx.coroutines.selects.onTimeout
import java.io.IOException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

/**
 * Tethering a Nikon on a USB cable: the same engine as Snap for Mac.
 *
 *  - Shutter from the tablet or the camera; every shot comes in as it's taken.
 *  - SAVE TO: CARD (JPEGs come over, RAWs stay on the card), BOTH (RAWs copied too,
 *    once shooting pauses), TABLET (straight from the camera's memory, no card needed).
 *  - RAW-only shooting is shown from the JPEG the camera puts inside each RAW.
 *  - COPY RATED RAWS fetches the card RAWs of starred shots.
 *  - Camera settings: the main ones up front, every other one under All camera settings.
 *
 * One USB thread does all camera talk; the screen sends it commands.
 */
class Tether(
    private val app: Application,
    private val settings: SettingsStore,
    private val store: SessionStore,
    private val scope: CoroutineScope,
    linkFactory: LinkFactory = AndroidLinks(app),
) {
    /** Where cameras come from (tests swap in a simulated one). */
    var linkFactory: LinkFactory = linkFactory

    enum class Phase { NONE, FOUND, ASKING, CONNECTING, CONNECTED, LOST }

    data class State(
        val phase: Phase = Phase.NONE,
        val model: String = "",
        val detail: String = "",
        val battery: Int? = null,
        val freeText: String = "",
        val shotsLeft: Long? = null,
        val noCard: Boolean = false,
        val saveTo: String = "both",
        val saveToNote: String = "",
        val rawQueue: Int = 0,
        val copying: String = "",
        val copyDone: Float = 0f,
        val ratedOnCard: Int = 0,
        val quick: List<NikonSettings.View> = emptyList(),
        val all: List<NikonSettings.View>? = null,
        val readingAll: Boolean = false,
        val reviewSupported: Boolean? = null,
        val shooting: Boolean = false,
        val shots: Int = 0,
        val lastTransferMs: Long = 0,
        val live: String = "off",                  // off | starting | on
        val liveZoom: String = "",
        val liveZooms: List<NikonSettings.Choice> = emptyList(),
        val bracket: String = "",                  // progress while a bracket runs
    ) {
        val connected get() = phase == Phase.CONNECTED
    }

    /** Where a camera link comes from (a real USB device, or a simulated camera in tests). */
    interface LinkFactory {
        fun available(): List<Candidate>
        fun hasPermission(c: Candidate): Boolean
        suspend fun ask(c: Candidate): Boolean
        fun open(c: Candidate): PtpIo?
    }

    class Candidate(val id: String, val product: Int, val label: String, val device: Any? = null)

    sealed class Cmd {
        object Shoot : Cmd()
        object Autofocus : Cmd()
        class Set(val code: Int, val value: Any) : Cmd()
        object ReadAll : Cmd()
        class SaveTo(val mode: String) : Cmd()
        object Review : Cmd()
        object CopyRated : Cmd()
        object Disconnect : Cmd()
        object Refresh : Cmd()
        class Live(val on: Boolean) : Cmd()
        class LiveZoom(val value: Any) : Cmd()
        /** A tap on the live picture (0..1 across / down): move the focus point there, then focus if [af]. */
        class LiveTap(val fx: Float, val fy: Float, val af: Boolean) : Cmd()
        class Bracket(val param: String, val shots: Int, val step: Double, val order: String) : Cmd()
    }

    private val _state = MutableStateFlow(State(saveTo = settings.now.saveTo))
    val state: StateFlow<State> = _state
    private val _notices = MutableSharedFlow<String>(extraBufferCapacity = 16)
    val notices: SharedFlow<String> = _notices
    /** The live view picture, with the focus point (fractions of the whole picture). */
    class LiveImage(val bitmap: android.graphics.Bitmap, val seq: Long, val afCx: Float, val afCy: Float,
                    val afW: Float, val afH: Float, val focused: Boolean, val zoomed: Boolean)
    private val _live = MutableStateFlow<LiveImage?>(null)
    val live: StateFlow<LiveImage?> = _live

    private val _arrived = MutableSharedFlow<Long>(extraBufferCapacity = 64)
    /** A new shot from the camera is in (its id): the screen shows it. */
    val arrived: SharedFlow<Long> = _arrived

    private val usb = Executors.newSingleThreadExecutor { Thread(it, "snap-usb").apply { isDaemon = true } }.asCoroutineDispatcher()
    private val cmds = Channel<Cmd>(Channel.UNLIMITED)
    private val db by lazy { NikonSettings(app.assets.open("nikon_settings.json").use { String(it.readBytes()) }) }

    private var cam: NikonCamera? = null
    private var io: PtpIo? = null
    private var loop: Job? = null
    private var userLeft = false              // DISCONNECT pressed: don't reconnect until the cable is replugged
    private var askedFor: String? = null

    // ------------------------------------------------------------------ log (no file names)

    private val logLines = ArrayDeque<String>()
    private val stamp = SimpleDateFormat("HH:mm:ss.SSS", Locale.US)
    fun log(s: String) = synchronized(logLines) {
        logLines.addLast(stamp.format(Date()) + "  " + s)
        while (logLines.size > 600) logLines.removeFirst()
    }
    fun logText(): String = synchronized(logLines) { logLines.joinToString("\n") }

    private val shotIds = HashMap<String, Int>()
    /** Shots are called "shot #n" in the log, never by file name. */
    private fun ref(name: String) = "shot #" + synchronized(shotIds) { shotIds.getOrPut(name.substringBeforeLast('.').lowercase()) { shotIds.size + 1 } } +
        " (" + name.substringAfterLast('.', "?").uppercase() + ")"

    private fun notice(s: String) { log("notice: $s"); _notices.tryEmit(s) }
    private fun update(f: (State) -> State) { _state.value = f(_state.value) }

    // ------------------------------------------------------------------ finding the camera

    private val detach = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) {
            if (i.action == UsbManager.ACTION_USB_DEVICE_DETACHED) {
                log("USB: a device was unplugged")
                userLeft = false; askedFor = null
                scope.launch { delay(300); scan() }
            }
        }
    }

    fun start() {
        runCatching {
            ContextCompat.registerReceiver(app, detach, IntentFilter(UsbManager.ACTION_USB_DEVICE_DETACHED), ContextCompat.RECEIVER_NOT_EXPORTED)
        }
        scope.launch {
            while (isActive) {
                if (!_state.value.connected && _state.value.phase != Phase.CONNECTING) scan()
                delay(2000)
            }
        }
    }

    /** Looks for a camera on the port; connects when allowed. */
    fun scan(userAsked: Boolean = false) {
        if (_state.value.connected || _state.value.phase == Phase.CONNECTING || _state.value.phase == Phase.ASKING) return
        val found = runCatching { linkFactory.available() }.getOrDefault(emptyList())
        val c = found.firstOrNull()
        if (c == null) {
            userLeft = false; askedFor = null
            if (_state.value.phase != Phase.NONE && _state.value.phase != Phase.LOST) update { it.copy(phase = Phase.NONE, detail = "") }
            if (_state.value.phase == Phase.LOST) update { it.copy(phase = Phase.NONE) }
            return
        }
        if (userLeft && !userAsked) return
        if (userAsked) userLeft = false
        if (linkFactory.hasPermission(c)) {
            if (userAsked || settings.now.cameraAutoConnect) connect(c)
            else update { it.copy(phase = Phase.FOUND, model = c.label, detail = "Tap CONNECT CAMERA") }
            return
        }
        update { it.copy(phase = Phase.FOUND, model = c.label, detail = "Snap needs permission to use the camera") }
        if (userAsked || (settings.now.cameraAutoConnect && askedFor != c.id)) {
            askedFor = c.id
            update { it.copy(phase = Phase.ASKING) }
            scope.launch {
                val ok = runCatching { linkFactory.ask(c) }.getOrDefault(false)
                log("USB: permission ${if (ok) "granted" else "refused"}")
                if (ok) { update { it.copy(phase = Phase.FOUND) }; connect(c) }
                else update { it.copy(phase = Phase.FOUND, detail = "Permission refused. Tap CONNECT CAMERA to ask again.") }
            }
        }
    }

    fun connectNow() = scan(userAsked = true)

    fun send(c: Cmd) {
        if (c is Cmd.SaveTo) { settings.update { it.copy(saveTo = c.mode) }; update { it.copy(saveTo = c.mode) } }
        if (!_state.value.connected) {
            if (c is Cmd.Shoot) notice("No camera connected.")
            return
        }
        cmds.trySend(c)
    }

    private fun connect(c: Candidate) {
        if (loop?.isActive == true) return
        update { it.copy(phase = Phase.CONNECTING, model = c.label, detail = "Connecting…") }
        loop = scope.launch(usb) {
            val link = linkFactory.open(c)
            if (link == null) {
                log("USB: couldn't open the camera's connection")
                update { it.copy(phase = Phase.FOUND, detail = "Couldn't open the camera. Unplug it, turn it off and on, plug it in again.") }
                return@launch
            }
            io = link
            val session = PtpSession(link) { log(it) }
            val camera = NikonCamera(session, c.product, db) { log(it) }
            try {
                camera.open()
                cam = camera
                setUp(camera)
                run(camera)
            } catch (e: Exception) {
                log("camera: connection ended (${e.javaClass.simpleName}: ${e.message})")
                if (e is PtpError) notice("The camera answered ${e.message}. Try turning it off and on.")
            } finally {
                runCatching { camera.close() }
                runCatching { link.close() }
                cam = null; io = null
                liveOn = false; _live.value = null
                while (cmds.tryReceive().isSuccess) { /* drop */ }
                val left = userLeft
                update {
                    it.copy(phase = if (left) Phase.FOUND else Phase.LOST, detail = if (left) "Disconnected. Tap CONNECT CAMERA." else
                        "The camera went away. Check the cable and that the camera is on.", quick = emptyList(), all = null,
                        battery = null, freeText = "", shooting = false, copying = "", live = "off", bracket = "")
                }
            }
        }
    }

    // ------------------------------------------------------------------ the engine

    private class RawJob(val handle: Long, val name: String, val size: Long, var shotId: Long?, val rated: Boolean = false, val inMemory: Boolean = false)
    private class Candidate2(val handle: Long, val info: ObjectInfo, val at: Long)

    private val rawQueue = ArrayList<RawJob>()
    private val rawCandidates = LinkedHashMap<String, Candidate2>()
    private var rawOnlyMode = false
    private var lastShotAt = 0L
    private var lastHealth = 0L
    private var pcForMemory = false
    private val views = LinkedHashMap<Int, NikonSettings.View>()
    private var memoryPending = false
    private var settingsDirty = HashSet<Int>()

    private val copyRaw get() = settings.now.saveTo != "card"
    private val toMemory get() = settings.now.saveTo == "tablet"

    private fun setUp(c: NikonCamera) {
        update { it.copy(phase = Phase.CONNECTED, model = c.model, detail = "", saveTo = settings.now.saveTo) }
        log("connected: ${c.model}, USB product %04x".format(c.usbProduct))
        // what Capture One sets: the camera's own shutter and Play stay usable while connected
        if (c.has(Ptp.DPC_NIKON_ApplicationMode)) c.setQuietly(Ptp.DPC_NIKON_ApplicationMode, 1L)
        applyDestination(c)
        applyReview(c)
        health(c, force = true)
        readMain(c)
        val pending = store.current.shots.count { it.rating > 0 && it.rawUri == null && it.card != null }
        update { it.copy(ratedOnCard = pending) }
    }

    private suspend fun run(c: NikonCamera) {
        while (true) {
            // select (not withTimeoutOrNull around receive, which can drop a command when the timeout races it)
            val wait = if (busyWithFiles() || liveOn) 5L else 80L
            val cmd = cmds.tryReceive().getOrNull() ?: select<Cmd?> {
                cmds.onReceive { it }
                onTimeout(wait) { null }
            }
            if (cmd is Cmd.Disconnect) { leave(c); return }
            if (cmd != null) handle(c, cmd)
            events(c)
            if (memoryPending) drainMemory(c)
            promoteRawOnly(c)
            if (liveOn) liveStep(c)
            if (rawQueue.isNotEmpty() && rawIdle() && (!liveOn || rawQueue.first().rated)) copyOneRaw(c)
            health(c)
            if (settingsDirty.isNotEmpty()) refreshSettings(c)
        }
    }

    private fun busyWithFiles() = memoryPending || rawCandidates.isNotEmpty()

    private fun rawIdle(): Boolean {
        if (rawQueue.first().rated) return true                     // COPY RATED RAWS: now
        val hold = if (settings.now.lcdReview) maxOf(3.0, settings.now.lcdHoldSec) else 3.0
        return System.currentTimeMillis() - lastShotAt > hold * 1000
    }

    private suspend fun handle(c: NikonCamera, cmd: Cmd) {
        when (cmd) {
            Cmd.Shoot -> shoot(c)
            Cmd.Autofocus -> {
                val ok = runCatching { c.autofocus() }.getOrDefault(false)
                if (!ok) notice("The camera couldn't focus.")
            }
            is Cmd.Set -> setSetting(c, cmd.code, cmd.value)
            Cmd.ReadAll -> readAll(c)
            is Cmd.SaveTo -> { applyDestination(c); trimQueueForCard() }
            Cmd.Review -> applyReview(c)
            Cmd.CopyRated -> queueRated()
            Cmd.Refresh -> { health(c, force = true); readMain(c) }
            is Cmd.Live -> setLive(c, cmd.on)
            is Cmd.LiveZoom -> { setSetting(c, Ptp.DPC_NIKON_LiveViewImageZoomRatio, cmd.value); publishZoom() }
            is Cmd.LiveTap -> liveTap(c, cmd)
            is Cmd.Bracket -> bracket(c, cmd)
            Cmd.Disconnect -> Unit
        }
    }

    private fun shoot(c: NikonCamera) {
        update { it.copy(shooting = true) }
        val t0 = System.currentTimeMillis()
        try {
            c.capture(toMemory)
            lastShotAt = System.currentTimeMillis()
            log("shutter: fired in ${lastShotAt - t0} ms${if (toMemory) " (to the camera's memory)" else ""}")
        } catch (e: PtpError) {
            log("shutter: refused ${e.message}")
            notice(when (e.code) {
                Ptp.RC_NIKON_OutOfFocus -> "The camera couldn't focus, so it didn't take the shot."
                Ptp.RC_StoreFull -> "The memory card is full."
                Ptp.RC_StoreNotAvailable -> "There's no memory card in the camera (or it can't be used). Use SAVE TO: TABLET to shoot without one."
                Ptp.RC_DeviceBusy -> "The camera is busy. Try again."
                else -> "The camera didn't take the shot (${e.message})."
            })
        } finally {
            update { it.copy(shooting = false) }
        }
    }

    private fun leave(c: NikonCamera) {
        log("disconnect: pressed")
        if (liveOn) setLive(c, false)
        userLeft = true
        if (pcForMemory) { c.controlMode(false); pcForMemory = false }
        if (toMemory && c.has(Ptp.DPC_NIKON_RecordingMedia)) c.setQuietly(Ptp.DPC_NIKON_RecordingMedia, 0L)
    }

    // ------------------------------------------------------------------ SAVE TO

    private fun applyDestination(c: NikonCamera) {
        val mem = toMemory
        var note = ""
        if (c.has(Ptp.DPC_NIKON_RecordingMedia)) {
            var ok = c.setQuietly(Ptp.DPC_NIKON_RecordingMedia, if (mem) 1L else 0L)
            if (mem && !ok) {
                log("SAVE TO TABLET: the camera refused its memory -- trying with PC mode")
                if (c.controlMode(true)) {
                    pcForMemory = true
                    ok = c.setQuietly(Ptp.DPC_NIKON_RecordingMedia, 1L)
                    if (ok) note = "The camera needed remote-control (PC) mode for SAVE TO: TABLET; its own shutter button may not work while it's on."
                }
            }
            if (!mem && pcForMemory) {
                pcForMemory = false
                c.controlMode(false)
                if (c.has(Ptp.DPC_NIKON_ApplicationMode)) c.setQuietly(Ptp.DPC_NIKON_ApplicationMode, 1L)
            }
            if (mem && !ok) note = "The camera didn't accept saving to the tablet only. Shots still go to its card."
            if (!mem && !ok) note = "The camera didn't switch back to recording on its card."
        } else if (mem) {
            note = "This camera can't send shots without saving them to its card. Shots still go to its card."
        }
        log("SAVE TO: ${settings.now.saveTo.uppercase()}" + if (note.isNotEmpty()) " -- $note" else "")
        update { it.copy(saveTo = settings.now.saveTo, saveToNote = note) }
        if (note.isNotEmpty()) notice(note)
    }

    private fun trimQueueForCard() {
        if (copyRaw) return
        val before = rawQueue.size
        rawQueue.removeAll { !it.rated && !it.inMemory }
        if (before != rawQueue.size) log("SAVE TO CARD: ${before - rawQueue.size} queued RAW file(s) left on the card")
        update { it.copy(rawQueue = rawQueue.size) }
    }

    private fun applyReview(c: NikonCamera) {
        val has = c.has(Ptp.DPC_NIKON_ImageReview)
        update { it.copy(reviewSupported = has) }
        if (has) c.setQuietly(Ptp.DPC_NIKON_ImageReview, if (settings.now.lcdReview) 1L else 0L)
    }

    // ------------------------------------------------------------------ events & new shots

    private suspend fun events(c: NikonCamera) {
        val list = c.events()
        for (e in list) {
            when (e.code) {
                Ptp.EC_ObjectAdded -> {
                    if (e.p1 == Ptp.SDRAM_OBJECT.toLong() and 0xFFFFFFFFL) memoryPending = true
                    else onAdded(c, e.p1)
                }
                Ptp.EC_NIKON_ObjectAddedInSDRAM, Ptp.EC_NIKON_CaptureCompleteRecInSdram -> memoryPending = true
                Ptp.EC_CaptureComplete -> lastShotAt = System.currentTimeMillis()
                Ptp.EC_DevicePropChanged -> if (e.p1 != 0L) settingsDirty.add(e.p1.toInt()) else settingsDirty.add(-1)
                Ptp.EC_StoreFull -> notice("The memory card is full.")
                Ptp.EC_StorageInfoChanged -> lastHealth = 0
            }
        }
        if (list.isNotEmpty()) log("events: " + list.joinToString(" ") { Ptp.hex(it.code) })
    }

    private suspend fun onAdded(c: NikonCamera, handle: Long) {
        val oi = try { c.objectInfo(handle) } catch (e: PtpError) { log("new file: no info (${e.message})"); return }
        if (oi.isFolder) return
        lastShotAt = System.currentTimeMillis()
        val name = oi.filename.ifEmpty { "DSC_%04d.JPG".format(handle and 0xFFFF) }
        when {
            oi.isJpeg -> receiveJpeg(c, handle, oi, name)
            RawFile.isRawName(name) -> onCardRaw(c, handle, oi, name)
            else -> log("new file: ${ref(name)} ignored (not a JPEG or NEF)")
        }
    }

    private suspend fun receiveJpeg(c: NikonCamera, handle: Long, oi: ObjectInfo, name: String) {
        val t0 = System.currentTimeMillis()
        val data = try { c.read(handle) } catch (e: PtpError) { log("download: ${ref(name)} failed ${e.message}"); notice("A shot couldn't be copied from the camera."); return }
        val t1 = System.currentTimeMillis()
        rawOnlyMode = false
        val shot = store.save(data, name)
        _arrived.tryEmit(shot.id)
        log("received ${ref(name)}: %.1f MB in %d ms, saved in %d ms".format(data.size / 1e6, t1 - t0, System.currentTimeMillis() - t1))
        update { it.copy(shots = it.shots + 1, lastTransferMs = t1 - t0) }
        val base = name.substringBeforeLast('.').lowercase()
        rawCandidates.remove(base)?.let { cand -> attachCardRaw(shot.id, cand.handle, cand.info, cand.info.filename) }
    }

    private suspend fun onCardRaw(c: NikonCamera, handle: Long, oi: ObjectInfo, name: String) {
        val shot = store.shotFor(name)
        if (shot != null && shot.card == null && shot.time > System.currentTimeMillis() - 120_000) {
            attachCardRaw(shot.id, handle, oi, name)
            return
        }
        val cand = Candidate2(handle, oi, System.currentTimeMillis())
        rawCandidates[name.substringBeforeLast('.').lowercase()] = cand
        if (rawOnlyMode) promoteRawOnly(c, force = true)
    }

    private suspend fun attachCardRaw(shotId: Long, handle: Long, oi: ObjectInfo, name: String) {
        store.update(shotId) { it.copy(card = CardRef(handle, name, oi.size)) }
        if (copyRaw) {
            rawQueue.add(RawJob(handle, name, oi.size, shotId))
            log("queued ${ref(name)} for copying when shooting pauses")
        }
        update { it.copy(rawQueue = rawQueue.size) }
    }

    /** RAWs with no JPEG (camera on RAW only): show the JPEG inside the RAW. */
    private suspend fun promoteRawOnly(c: NikonCamera, force: Boolean = false) {
        if (rawCandidates.isEmpty()) return
        val now = System.currentTimeMillis()
        for ((base, cand) in rawCandidates.entries.toList()) {
            if (!force && !rawOnlyMode && now - cand.at < 1500) continue
            rawCandidates.remove(base)
            rawOnlyMode = true
            val name = cand.info.filename
            val t0 = System.currentTimeMillis()
            val preview = runCatching { c.previewFromRaw(cand.handle, cand.info.size) }.getOrNull()
            if (preview != null) {
                val shot = store.savePreviewOnly(preview, name, CardRef(cand.handle, name, cand.info.size))
                _arrived.tryEmit(shot.id)
                log("RAW only: ${ref(name)} shown from its built-in JPEG (%.1f MB, %d ms)".format(preview.size / 1e6, System.currentTimeMillis() - t0))
                update { it.copy(shots = it.shots + 1) }
                if (copyRaw) { rawQueue.add(RawJob(cand.handle, name, cand.info.size, shot.id)); update { it.copy(rawQueue = rawQueue.size) } }
            } else {
                // no partial reads: copy the whole RAW now and show it from the copy
                log("RAW only: ${ref(name)} -- copying the whole RAW to show it")
                val saved = copyRawFile(c, RawJob(cand.handle, name, cand.info.size, null)) ?: continue
                val pv = store.readPreviewFromRaw(saved.first) ?: continue
                val shot = store.addRawOnly(pv, saved.first, saved.second, name)
                _arrived.tryEmit(shot.id)
                store.update(shot.id) { it.copy(card = CardRef(cand.handle, name, cand.info.size)) }
                update { it.copy(shots = it.shots + 1) }
            }
        }
    }

    // ------------------------------------------------------------------ straight to the tablet (camera memory)

    /** One shot out of the camera's memory: its JPEG and / or RAW. */
    private class MemShot(var jpeg: Pair<ByteArray, String>? = null, var raw: Pair<android.net.Uri, String>? = null, var rawCamName: String = "")

    /**
     * Shots kept in the camera's memory (SAVE TO: TABLET). Several can be waiting (a burst,
     * a bracket): they come out oldest first, a JPEG and a RAW in a row being one shot.
     */
    private suspend fun drainMemory(c: NikonCamera) {
        memoryPending = false
        val h = Ptp.SDRAM_OBJECT.toLong() and 0xFFFFFFFFL
        var shot = MemShot()
        var number = settings.now.memoryCounter + 1
        var done = 0
        suspend fun finish() {
            if (shot.jpeg == null && shot.raw == null) return
            settings.update { it.copy(memoryCounter = number % 10000) }
            number = number % 10000 + 1
            lastShotAt = System.currentTimeMillis()
            val j = shot.jpeg; val r = shot.raw
            if (j != null) {
                val saved = store.save(j.first, j.second)
                if (r != null) store.update(saved.id) { it.copy(rawUri = r.first.toString(), rawName = r.second) }
                _arrived.tryEmit(saved.id)
            } else if (r != null) {
                val pv = store.readPreviewFromRaw(r.first)
                if (pv != null) _arrived.tryEmit(store.addRawOnly(pv, r.first, r.second, shot.rawCamName).id)
                else notice("A RAW was saved, but its picture couldn't be shown.")
            }
            update { it.copy(shots = it.shots + 1) }
            done++
            shot = MemShot()
        }
        for (i in 0 until 60) {
            val oi = try { c.objectInfo(h) } catch (e: Exception) { break }
            val isJpeg = oi.isJpeg
            if ((isJpeg && shot.jpeg != null) || (!isJpeg && shot.raw != null)) finish()   // the next shot starts
            val ext = if (isJpeg) "JPG" else "NEF"
            val camName = oi.filename.takeIf { it.isNotEmpty() && !it.startsWith("capt", true) }?.let {
                it.substringBeforeLast('.') + "." + ext
            } ?: "%s_%04d.%s".format(settings.now.memoryPrefix.ifEmpty { "SNAP" }, number, ext)
            val t0 = System.currentTimeMillis()
            try {
                if (isJpeg) shot.jpeg = c.read(h) to camName
                else {
                    shot.rawCamName = camName
                    shot.raw = copyRawFile(c, RawJob(h, camName, oi.size, null, inMemory = true)) ?: break
                }
            } catch (e: PtpError) {
                log("camera memory: ${ref(camName)} failed ${e.message}")
                break
            }
            log("camera memory: ${ref(camName)} %.1f MB in %d ms".format(oi.size / 1e6, System.currentTimeMillis() - t0))
            runCatching { c.deleteFromMemory(h) }.onFailure { log("camera memory: couldn't clear (${it.message})") }
        }
        finish()
        if (done > 1) log("camera memory: $done shots")
    }

    // ------------------------------------------------------------------ RAW copies

    private fun queueRated() {
        val wanted = store.current.shots.filter { it.rating > 0 && it.rawUri == null && it.card != null }
            .filter { s -> rawQueue.none { it.shotId == s.id } }
        if (wanted.isEmpty()) {
            notice("Every rated shot's RAW is already on the tablet.")
            update { it.copy(ratedOnCard = 0) }
            return
        }
        val jobs = wanted.map { RawJob(it.card!!.handle, it.card.name, it.card.size, it.id, rated = true) }
        rawQueue.removeAll { j -> jobs.any { it.shotId == j.shotId } }
        rawQueue.addAll(0, jobs)
        log("COPY RATED RAWS: ${jobs.size} RAW file(s) queued")
        notice("Copying ${jobs.size} rated RAW${if (jobs.size == 1) "" else "s"} from the card…")
        update { it.copy(rawQueue = rawQueue.size) }
    }

    private suspend fun copyOneRaw(c: NikonCamera) {
        val job = rawQueue.removeAt(0)
        update { it.copy(rawQueue = rawQueue.size + 1) }
        // the card may have changed since (reconnected, files deleted): check it's the same file
        val ok = runCatching { c.objectInfo(job.handle) }.getOrNull()?.let { it.filename.equals(job.name, true) && it.size == job.size } ?: false
        if (!ok) {
            log("RAW copy: ${ref(job.name)} is no longer on the card where it was")
            notice("A RAW couldn't be found on the card any more (card changed?).")
        } else {
            val t0 = System.currentTimeMillis()
            val res = copyRawFile(c, job)
            if (res != null) log("RAW copy: ${ref(job.name)} %.1f MB in %d ms".format(job.size / 1e6, System.currentTimeMillis() - t0))
        }
        val pending = store.current.shots.count { it.rating > 0 && it.rawUri == null && it.card != null }
        update { it.copy(rawQueue = rawQueue.size, copying = "", copyDone = 0f, ratedOnCard = pending) }
        if (rawQueue.isEmpty() && job.rated) notice("Rated RAWs copied.")
    }

    /**
     * Copies a RAW into the session folder in pieces; a shutter press in between still
     * fires straight away (the copy carries on after it).
     */
    private suspend fun copyRawFile(c: NikonCamera, job: RawJob): Pair<android.net.Uri, String>? {
        update { it.copy(copying = job.name.substringAfterLast('.').uppercase(), copyDone = 0f) }
        return try {
            store.saveRaw(job.shotId, job.name) { out ->
                val piece = 4L * 1024 * 1024
                val partial = c.can(Ptp.GetPartialObject) && !job.inMemory
                if (partial) {
                    var off = 0L
                    while (off < job.size) {
                        val n = minOf(piece, job.size - off)
                        val b = c.readPart(job.handle, off, n) ?: throw IOException("partial read refused")
                        if (b.isEmpty()) throw IOException("empty piece")
                        out.write(b)
                        off += b.size
                        update { it.copy(copyDone = off.toFloat() / job.size) }
                        shutterBetweenPieces(c)
                    }
                } else {
                    c.download(job.handle, PtpSession.StreamSink(out) { d, t -> if (t > 0) update { it.copy(copyDone = d.toFloat() / t) } })
                }
            }
        } catch (e: Exception) {
            log("RAW copy: ${ref(job.name)} failed (${e.javaClass.simpleName}: ${e.message})")
            if (e is IOException && e.message?.contains("timed out") == true) throw e   // the link is gone
            notice("A RAW couldn't be copied from the camera.")
            null
        } finally {
            update { it.copy(copying = "", copyDone = 0f) }
        }
    }

    /** Called from inside a RAW copy: a waiting shutter press goes first. */
    private fun shutterBetweenPieces(c: NikonCamera) {
        val next = cmds.tryReceive().getOrNull() ?: return
        if (next is Cmd.Shoot) shoot(c) else cmds.trySend(next)     // the rest waits for the copy
    }

    // ------------------------------------------------------------------ live view

    private var liveOn = false
    private var liveSeq = 0L
    private var liveNextAt = 0L
    private var liveFailSince = 0L
    private var liveRestarts = 0
    private var lastFrame: NikonCamera.LiveFrame? = null

    private fun setLive(c: NikonCamera, on: Boolean) {
        if (on == liveOn) return
        if (!on) {
            liveOn = false
            c.endLiveView()
            _live.value = null
            update { it.copy(live = "off") }
            log("live view: off")
            return
        }
        if (!c.can(Ptp.NIKON_StartLiveView)) { notice("This camera can't show live view over USB."); return }
        update { it.copy(live = "starting") }
        val code = c.startLiveView()
        if (code != Ptp.RC_OK) {
            val why = c.liveViewBlockers()
            log("live view: refused ${Ptp.hex(code)}" + if (why.isNotEmpty()) " (${why.size} reason(s))" else "")
            notice("The camera won't start live view" + if (why.isNotEmpty()) ": " + why.joinToString("; ") + "." else " right now (${Ptp.hex(code)}).")
            update { it.copy(live = "off") }
            return
        }
        liveOn = true
        liveFailSince = 0; liveRestarts = 0; liveNextAt = 0
        log("live view: on")
        update { it.copy(live = "on") }
        publishZoom()
    }

    private fun publishZoom() {
        val z = views[Ptp.DPC_NIKON_LiveViewImageZoomRatio]
        update { it.copy(liveZoom = z?.current ?: "", liveZooms = z?.choices ?: emptyList()) }
    }

    private fun liveStep(c: NikonCamera) {
        val now = System.currentTimeMillis()
        if (now < liveNextAt) return
        liveNextAt = now + 50                                       // up to 20 frames a second
        val (f, code) = c.liveFrame()
        if (f == null) {
            if (code == Ptp.RC_DeviceBusy) return
            if (liveFailSince == 0L) liveFailSince = now
            // the camera left live view (a shot on some bodies, its own LV button): start it again
            if (code == Ptp.RC_NIKON_NotLiveView && liveRestarts < 3) {
                liveRestarts++
                log("live view: camera left live view -- starting it again")
                if (c.startLiveView() == Ptp.RC_OK) return
            }
            if (now - liveFailSince > 4000) {
                val why = c.liveViewBlockers()
                liveOn = false; _live.value = null
                c.endLiveView()
                update { it.copy(live = "off") }
                notice("Live view stopped" + if (why.isNotEmpty()) ": " + why.joinToString("; ") + "." else ".")
            }
            return
        }
        liveFailSince = 0
        if (liveRestarts > 0 && now - lastShotAt > 3000) liveRestarts = 0
        val bmp = android.graphics.BitmapFactory.decodeByteArray(f.jpeg, 0, f.jpeg.size) ?: return
        lastFrame = f
        val zoomed = (views[Ptp.DPC_NIKON_LiveViewImageZoomRatio]?.desc?.current as? Number)?.toLong()?.let { it != 0L } ?: false
        val W = f.sensorW.coerceAtLeast(1).toFloat(); val H = f.sensorH.coerceAtLeast(1).toFloat()
        _live.value = LiveImage(bmp, ++liveSeq, f.afX / W, f.afY / H, f.afW / W, f.afH / H, f.focused, zoomed)
    }

    private fun liveTap(c: NikonCamera, t: Cmd.LiveTap) {
        val f = lastFrame
        if (!liveOn || f == null || f.sensorW == 0) { notice("The focus point position isn't available from this camera."); return }
        val x = (t.fx.coerceIn(0f, 1f) * f.sensorW).toInt().coerceIn(f.afW / 2, f.sensorW - f.afW / 2)
        val y = (t.fy.coerceIn(0f, 1f) * f.sensorH).toInt().coerceIn(f.afH / 2, f.sensorH - f.afH / 2)
        if (!c.moveAfPoint(x, y)) {
            notice("The camera didn't accept the new focus point (some AF-area modes, such as face-priority or wide auto, choose it themselves).")
            return
        }
        log("live view: focus point moved")
        liveNextAt = 0
        if (t.af && !c.autofocus()) notice("The camera couldn't focus.")
    }

    // ------------------------------------------------------------------ bracketing

    /** EV of a shutter or exposure-compensation value (null = can't bracket from it). */
    private fun evOf(v: NikonSettings.View, raw: Long): Double? = when (v.def.kind) {
        "exptime" -> if (raw <= 0 || raw >= 0xFFFFFFF0L) null else Math.log(raw / 10000.0) / Math.log(2.0)
        "nikonshutter" -> {
            val x = (raw shr 16) and 0xFFFF; val y = raw and 0xFFFF
            if (raw >= 0xFFFFFFF0L || x == 0L || y == 0L) null else Math.log(x.toDouble() / y) / Math.log(2.0)
        }
        "expcomp" -> raw / 1000.0
        else -> null
    }

    private fun bracket(c: NikonCamera, b: Cmd.Bracket) {
        val names = if (b.param == "shutter") listOf("shutterspeed", "shutterspeed2") else listOf("exposurecompensation")
        val v = names.firstNotNullOfOrNull { n -> views.values.firstOrNull { it.def.name == n } }
        if (v == null) { notice("This camera doesn't offer ${if (b.param == "shutter") "shutter speed" else "exposure compensation"} over USB."); return }
        if (!v.writable) { notice(if (b.param == "shutter") "The camera won't let Snap change the shutter speed (use M mode, or bracket exposure compensation)." else "The camera won't let Snap change exposure compensation right now."); return }
        val cur = (v.desc.current as? Number)?.toLong() ?: return
        val base = evOf(v, cur) ?: run { notice(if (b.param == "shutter") "Set a normal shutter speed first (not Bulb / Time)." else "The exposure compensation couldn't be read."); return }
        val table = (v.desc.enumValues ?: emptyList()).mapNotNull { r -> (r as? Number)?.toLong()?.let { l -> evOf(v, l)?.let { it to l } } }
        // shutter: a longer time is a brighter picture, so +EV = longer
        val plan = ArrayList<Long>()
        for (off in bracketOffsets(b.shots.coerceIn(2, 9), b.step.coerceIn(0.3, 3.0), b.order)) {
            val want = base + off
            val best = table.minByOrNull { Math.abs(it.first - want) }
            if (best == null || Math.abs(best.first - want) > 0.2) {
                notice("The camera can't go ${NikonSettings.ev(off)} EV from where it is now -- fewer shots, a smaller step, or a setting nearer the middle.")
                return
            }
            plan.add(best.second)
        }
        log("bracket: ${plan.size} shots on ${v.def.name}")
        var fired = 0
        try {
            for ((i, value) in plan.withIndex()) {
                update { it.copy(bracket = "Bracket ${i + 1} of ${plan.size}") }
                try { c.set(v.def.code, value, v.desc.type) } catch (e: PtpError) {
                    notice("The camera wouldn't take ${v.def.label} = ${value}."); break
                }
                shoot(c)
                fired++
                // let the exposure finish (and the files start coming) before the next change
                val secs = if (b.param == "shutter") (evOf(v, value)?.let { Math.pow(2.0, it) } ?: 0.0) else 0.0
                val end = System.currentTimeMillis() + (Math.min(35.0, secs + 0.3) * 1000).toLong()
                while (System.currentTimeMillis() < end) { Thread.sleep(50) }
                c.ready(5000)
            }
        } finally {
            c.setQuietly(v.def.code, cur)
            settingsDirty.add(v.def.code)
            update { it.copy(bracket = "") }
            log("bracket: $fired of ${plan.size} fired; setting put back")
        }
    }

    /** "0-+" = 0, -1, +1, -2, +2 ... (the camera's own order); "-0+" = darkest to brightest. */
    fun bracketOffsets(shots: Int, step: Double, order: String): List<Double> {
        val k = maxOf(1, (shots - 1) / 2)
        if (order == "-0+") return (-k..k).map { it * step }
        val out = arrayListOf(0.0)
        for (i in 1..k) { out += -i * step; out += i * step }
        return out
    }

    // ------------------------------------------------------------------ health

    private fun health(c: NikonCamera, force: Boolean = false) {
        val now = System.currentTimeMillis()
        if (!force && now - lastHealth < 15_000) return
        if (!force && now - lastShotAt < 2000) return
        lastHealth = now
        val bat = c.desc(Ptp.DPC_BatteryLevel)?.let { NikonSettings.batteryPercent(it) }
        val ids = c.storageIds()
        val infos = ids.mapNotNull { c.storageInfo(it) }
        val free = infos.sumOf { it.freeBytes }
        val shots = infos.sumOf { if (it.freeImages in 1..0xFFFFFFFEL) it.freeImages else 0L }
        val text = if (infos.isEmpty()) "No card" else "%.1f GB free".format(free / 1e9)
        update { it.copy(battery = bat, freeText = text, shotsLeft = shots.takeIf { s -> s > 0 }, noCard = infos.isEmpty()) }
        if (force) log("health: battery ${bat ?: "?"}%, ${infos.size} card(s), $text")
        if (bat != null && bat <= 15 && force) notice("The camera's battery is low ($bat%).")
    }

    // ------------------------------------------------------------------ settings

    private fun quickNames() = settings.now.quick

    private fun readMain(c: NikonCamera) {
        val all = c.readSettings()
        views.clear()
        all.forEach { views[it.def.code] = it }
        publishSettings(full = false)
        log("settings: ${all.size} read; main: " + _state.value.quick.joinToString(", ") { it.def.name })
    }

    private fun readAll(c: NikonCamera) {
        update { it.copy(readingAll = true) }
        readMain(c)
        publishSettings(full = true)
        update { it.copy(readingAll = false) }
    }

    private fun publishSettings(full: Boolean) {
        val byName = views.values.associateBy { it.def.name }
        val quick = quickNames().mapNotNull { byName[it] }
        update { it.copy(quick = quick, all = if (full || it.all != null) views.values.toList() else it.all) }
    }

    private fun refreshSettings(c: NikonCamera) {
        val codes = if (-1 in settingsDirty) views.keys.toSet() else settingsDirty.toSet()
        settingsDirty.clear()
        for (code in codes) {
            val old = views[code] ?: continue
            val d = c.desc(code) ?: continue
            val v = if (old.def.kind == "raw") db.rawView(d) else db.view(old.def, d) ?: continue
            views[code] = v
        }
        publishSettings(full = false)
    }

    private fun setSetting(c: NikonCamera, code: Int, value: Any) {
        val v = views[code]
        val label = v?.def?.label ?: Ptp.hex(code)
        try {
            c.set(code, value, v?.desc?.type)
            log("setting: $label -> $value")
        } catch (e: PtpError) {
            log("setting: $label refused ${e.message}")
            notice("The camera didn't accept that $label" + when (e.code) {
                Ptp.RC_DeviceBusy -> " (it was busy)."
                Ptp.RC_InvalidDevicePropValue -> " value."
                else -> " (${e.message})."
            })
        }
        settingsDirty.add(code)
        refreshSettings(c)
    }

    /** Settings the engine manages itself: shown, never changed from the panel. */
    fun managed(v: NikonSettings.View) = v.def.name in MANAGED || v.def.code in MANAGED_CODES

    companion object {
        val MANAGED = setOf("recordingmedia", "applicationmode", "imagereview", "liveviewimagezoomratio", "capturetarget", "controlmode")
        val MANAGED_CODES = setOf(Ptp.DPC_NIKON_RecordingMedia, Ptp.DPC_NIKON_ApplicationMode, Ptp.DPC_NIKON_ImageReview,
            Ptp.DPC_NIKON_LiveViewImageZoomRatio, Ptp.DPC_NIKON_LiveViewStatus)
    }
}

/** Real USB devices. */
class AndroidLinks(private val ctx: Context) : Tether.LinkFactory {
    override fun available() = UsbLink.cameras(ctx).map { Tether.Candidate(it.deviceName, it.productId, it.productName ?: "Camera", it) }
    override fun hasPermission(c: Tether.Candidate) = ctx.getSystemService(UsbManager::class.java)?.hasPermission(c.device as UsbDevice) == true
    override suspend fun ask(c: Tether.Candidate) = withContext(kotlinx.coroutines.Dispatchers.Main) { UsbLink.requestPermission(ctx, c.device as UsbDevice) }
    override fun open(c: Tether.Candidate): PtpIo? = UsbLink.open(ctx, c.device as UsbDevice)
}
