package app.snap.tether.camera

import java.io.IOException

/**
 * A Nikon body over PTP: what it is, its settings, shooting, its files, live view.
 * All calls block (the tether engine runs them on its own USB thread).
 */
class NikonCamera(
    val ptp: PtpSession,
    val usbProduct: Int,
    private val db: NikonSettings,
    private val log: (String) -> Unit,
) {
    lateinit var info: DeviceInfo
        private set
    var props: Set<Int> = emptySet()
        private set
    val model get() = info.model.removePrefix("NIKON ").removePrefix("Nikon ").trim().ifEmpty { "Nikon" }

    fun open() {
        info = DeviceInfo.parse(ptp.call(Ptp.GetDeviceInfo).data!!)
        ptp.openSession()
        val p = info.properties.toMutableSet()
        if (info.supports(Ptp.NIKON_GetVendorPropCodes)) {
            runCatching { p += PtpReader(ptp.call(Ptp.NIKON_GetVendorPropCodes).data!!).u16Array() }
        }
        props = p
        log("camera: ${info.manufacturer} $model, firmware ${info.deviceVersion}, ${info.operations.size} operations, ${p.size} settings")
    }

    fun close() { runCatching { ptp.closeSession() } }

    fun has(code: Int) = code in props
    fun can(op: Int) = info.supports(op)

    // ------------------------------------------------------------------ settings

    fun desc(code: Int): PropDesc? {
        if (!has(code)) return null
        val r = runCatching { ptp.transact(Ptp.GetDevicePropDesc, longArrayOf(code.toLong())) }.getOrNull() ?: return null
        if (!r.ok || r.data == null) return null
        return runCatching { PropDesc.parse(r.data) }.getOrNull()
    }

    /** Sets a setting (waits out "busy"). Throws PtpError with the camera's refusal. */
    fun set(code: Int, value: Any, type: Int? = null) {
        val t = type ?: desc(code)?.type ?: throw PtpError(Ptp.RC_DevicePropNotSupported)
        val data = PtpWriter().value(t, value).bytes()
        var tries = 0
        while (true) {
            val r = ptp.transact(Ptp.SetDevicePropValue, longArrayOf(code.toLong()), out = data)
            if (r.ok) { ready(3000); return }
            if (r.code == Ptp.RC_DeviceBusy && tries++ < 60) { Thread.sleep(30); continue }
            throw PtpError(r.code, Ptp.SetDevicePropValue)
        }
    }

    fun setQuietly(code: Int, value: Any): Boolean = runCatching { set(code, value) }.isSuccess

    /** Every setting this body has, each as libgphoto2 would show it; unnamed ones raw. */
    fun readSettings(): List<NikonSettings.View> {
        val out = ArrayList<NikonSettings.View>()
        val names = HashSet<String>()
        val codes = HashSet<Int>()
        val descs = HashMap<Int, PropDesc?>()
        fun d(code: Int) = descs.getOrPut(code) { desc(code) }
        for (def in db.candidates(usbProduct)) {
            if (def.name in names || !has(def.code)) continue
            val ds = d(def.code) ?: continue
            val v = db.view(def, ds) ?: continue
            out.add(v); names.add(def.name); codes.add(def.code)
        }
        for (code in props.sorted()) {
            if (code in codes) continue
            val ds = d(code) ?: continue
            out.add(db.rawView(ds))
        }
        return out
    }

    // ------------------------------------------------------------------ shooting

    /** Waits until the camera says it's ready (Nikon DeviceReady). Returns the last answer. */
    fun ready(timeoutMs: Long = 10_000): Int {
        if (!can(Ptp.NIKON_DeviceReady)) return Ptp.RC_OK
        val end = System.currentTimeMillis() + timeoutMs
        while (true) {
            val r = ptp.transact(Ptp.NIKON_DeviceReady)
            if (r.code != Ptp.RC_DeviceBusy) return r.code
            if (System.currentTimeMillis() > end) return r.code
            Thread.sleep(20)
        }
    }

    private var triggerForm = 0

    /**
     * Fires the shutter as Capture One does: one command, no mode switch.
     * [toMemory] = into the camera's memory buffer (SDRAM) for the tablet only.
     */
    fun capture(toMemory: Boolean) {
        val end = System.currentTimeMillis() + 5000
        var last = Ptp.RC_GeneralError
        while (System.currentTimeMillis() < end) {
            val (op, params) = when {
                !can(Ptp.NIKON_InitiateCaptureRecInMedia) -> Ptp.InitiateCapture to longArrayOf(0, 0)
                toMemory -> Ptp.NIKON_InitiateCaptureRecInMedia to longArrayOf(0xFFFFFFFFL, 1)
                triggerForm == 0 -> Ptp.NIKON_InitiateCaptureRecInMedia to longArrayOf(0xFFFFFFFFL, 0)
                triggerForm == 1 -> Ptp.NIKON_InitiateCaptureRecInMedia to longArrayOf(0xFFFFFFFFL)
                else -> Ptp.InitiateCapture to longArrayOf(0, 0)
            }
            val r = ptp.transact(op, params)
            last = r.code
            when (r.code) {
                Ptp.RC_OK -> return
                Ptp.RC_DeviceBusy, Ptp.RC_NIKON_Bulb_Release_Busy, Ptp.RC_NIKON_Silent_Release_Busy -> Thread.sleep(30)
                Ptp.RC_OperationNotSupported, Ptp.RC_ParameterNotSupported, Ptp.RC_GeneralError ->
                    if (!toMemory && triggerForm < 2) { triggerForm++; log("trigger: ${Ptp.hex(r.code)} -- trying the next form") }
                    else throw PtpError(r.code, op)
                else -> throw PtpError(r.code, op)
            }
        }
        throw PtpError(last)
    }

    /** Autofocus (Nikon AfDrive). True = focused, false = couldn't focus. */
    fun autofocus(): Boolean {
        if (!can(Ptp.NIKON_AfDrive)) return false
        val r = ptp.transact(Ptp.NIKON_AfDrive)
        if (!r.ok) return false
        return ready(6000) == Ptp.RC_OK
    }

    /** Camera / PC control mode (0 = camera, 1 = PC). */
    fun controlMode(pc: Boolean): Boolean =
        can(Ptp.NIKON_ChangeCameraMode) && ptp.transact(Ptp.NIKON_ChangeCameraMode, longArrayOf(if (pc) 1 else 0)).ok

    // ------------------------------------------------------------------ events

    private var eventsEx: Boolean? = null

    fun events(): List<PtpEvent> {
        if (eventsEx == null) eventsEx = can(Ptp.NIKON_GetEventEx)
        if (eventsEx == true) {
            val r = ptp.transact(Ptp.NIKON_GetEventEx)
            if (r.ok) return NikonEvents.parseEx(r.data ?: ByteArray(0))
            if (r.code == Ptp.RC_OperationNotSupported) eventsEx = false else return emptyList()
        }
        if (!can(Ptp.NIKON_GetEvent)) return emptyList()
        val r = ptp.transact(Ptp.NIKON_GetEvent)
        return if (r.ok) NikonEvents.parse(r.data ?: ByteArray(0)) else emptyList()
    }

    // ------------------------------------------------------------------ storage & files

    fun storageIds(): List<Long> =
        runCatching { PtpReader(ptp.call(Ptp.GetStorageIDs).data!!).u32Array() }.getOrDefault(emptyList())
            .filter { it and 0xFFFF != 0L }       // low half 0 = slot without a card

    fun storageInfo(id: Long): StorageInfo? =
        runCatching { StorageInfo.parse(ptp.call(Ptp.GetStorageInfo, id).data!!) }.getOrNull()

    fun objectInfo(handle: Long): ObjectInfo = ObjectInfo.parse(ptp.call(Ptp.GetObjectInfo, handle).data!!)

    fun download(handle: Long, sink: PtpSession.Sink, timeoutMs: Int = 30_000) {
        ptp.call(Ptp.GetObject, handle, sink = sink, timeoutMs = timeoutMs)
    }

    fun read(handle: Long): ByteArray = ptp.call(Ptp.GetObject, handle, timeoutMs = 30_000).data!!

    fun readPart(handle: Long, offset: Long, length: Long): ByteArray? {
        if (!can(Ptp.GetPartialObject)) return null
        val r = ptp.transact(Ptp.GetPartialObject, longArrayOf(handle, offset, length), timeoutMs = 20_000)
        return if (r.ok) r.data else null
    }

    fun thumb(handle: Long): ByteArray? = runCatching { ptp.call(Ptp.GetThumb, handle).data }.getOrNull()

    /** Removes a shot from the camera's memory buffer once it's on the tablet. */
    fun deleteFromMemory(handle: Long) {
        val r = ptp.transact(Ptp.DeleteObject, longArrayOf(handle, 0))
        if (!r.ok && can(Ptp.NIKON_DelImageSDRAM)) ptp.transact(Ptp.NIKON_DelImageSDRAM, longArrayOf(handle))
    }

    /** The camera's JPEG from inside a NEF on the card, without copying the whole RAW. */
    fun previewFromRaw(handle: Long, size: Long): ByteArray? {
        val head = readPart(handle, 0, minOf(size, 256 * 1024L)) ?: return null
        val f = RawFile.findJpeg(head, size) ?: return null
        val jpeg = if (f.start + f.length <= head.size) head.copyOfRange(f.start.toInt(), (f.start + f.length).toInt())
        else readPart(handle, f.start, f.length) ?: return null
        if (jpeg.size < 4 || jpeg[0] != 0xFF.toByte() || jpeg[1] != 0xD8.toByte()) return null
        return RawFile.withOrientation(jpeg, f.orientation)
    }

    // ------------------------------------------------------------------ live view

    class LiveFrame(
        val jpeg: ByteArray,
        val lvW: Int, val lvH: Int,          // live view frame size
        val sensorW: Int, val sensorH: Int,  // the whole-image coordinate space
        val afW: Int, val afH: Int, val afX: Int, val afY: Int,  // AF box (centre) in that space
        val focused: Boolean,
    )

    fun startLiveView(): Int {
        if (!can(Ptp.NIKON_StartLiveView)) return Ptp.RC_OperationNotSupported
        val r = ptp.transact(Ptp.NIKON_StartLiveView)
        if (!r.ok && r.code != Ptp.RC_NIKON_InvalidStatus) return r.code
        val end = System.currentTimeMillis() + 5000
        while (System.currentTimeMillis() < end) {
            val c = ready(1000)
            if (c == Ptp.RC_OK) return Ptp.RC_OK
            if (c != Ptp.RC_DeviceBusy) return c
        }
        return Ptp.RC_DeviceBusy
    }

    fun endLiveView() {
        if (can(Ptp.NIKON_EndLiveView)) runCatching { ptp.transact(Ptp.NIKON_EndLiveView); ready(3000) }
    }

    /** One live view frame; null + code when the camera says it isn't in live view (any more). */
    fun liveFrame(): Pair<LiveFrame?, Int> {
        val r = ptp.transact(Ptp.NIKON_GetLiveViewImg, timeoutMs = 4000)
        if (!r.ok) return null to r.code
        val d = r.data ?: return null to Ptp.RC_GeneralError
        var at = -1
        for (i in 0 until minOf(d.size - 2, 2048)) {
            if (d[i] == 0xFF.toByte() && d[i + 1] == 0xD8.toByte() && d[i + 2] == 0xFF.toByte()) { at = i; break }
        }
        if (at < 0) return null to Ptp.RC_GeneralError
        fun be(o: Int) = if (o + 1 < at) ((d[o].toInt() and 0xFF) shl 8) or (d[o + 1].toInt() and 0xFF) else 0
        val f = LiveFrame(
            d.copyOfRange(at, d.size),
            be(8), be(10), be(12), be(14), be(24), be(26), be(28), be(30),
            at > 48 && d[48].toInt() != 1,
        )
        return f to Ptp.RC_OK
    }

    /** Moves the AF point (live view coordinates in the whole-image space). */
    fun moveAfPoint(x: Int, y: Int): Boolean =
        can(Ptp.NIKON_ChangeAfArea) && ptp.transact(Ptp.NIKON_ChangeAfArea, longArrayOf(x.toLong(), y.toLong())).ok

    /** Reasons the camera won't start live view, as Nikon's bit list says. */
    fun liveViewBlockers(): List<String> {
        val d = desc(Ptp.DPC_NIKON_LiveViewProhibitCondition) ?: return emptyList()
        val v = (d.current as? Number)?.toLong() ?: return emptyList()
        return LV_REASONS.filter { (bit, _) -> v and (1L shl bit) != 0L }.map { it.second }
    }

    companion object {
        val LV_REASONS = listOf(
            2 to "a burst is still being taken", 4 to "the shutter button is fully pressed",
            5 to "the lens is not at its minimum aperture", 8 to "the battery is too low",
            9 to "TTL flash mode is set", 12 to "a shot is still waiting in the camera's memory",
            14 to "there is no memory card", 15 to "the camera is still processing",
            17 to "the camera is too hot", 18 to "the memory card is locked",
            19 to "there is a memory card error", 20 to "the memory card is not formatted",
            21 to "the shutter is on Bulb", 22 to "mirror-up mode is set", 24 to "the lens is retracted",
            31 to "the exposure mode is not P, S, A or M",
        )
    }
}

class CameraGone(msg: String) : IOException(msg)
