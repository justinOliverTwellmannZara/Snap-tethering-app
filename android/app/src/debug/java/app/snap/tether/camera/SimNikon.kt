package app.snap.tether.camera

import java.io.ByteArrayOutputStream

/**
 * A pretend Nikon on the other end of the USB cable, for tests (debug builds only).
 * Speaks PTP bulk containers like the real thing, including the empty packet after
 * data that ends exactly on a USB packet boundary. Models a D810 (0x0436) or a Z8 (0x0451).
 */
class SimNikon(
    val product: Int = 0x0436,
    private val makeJpeg: (Int) -> ByteArray,
    private val rawPadding: Int = 5 * 1024 * 1024 + 123,
) : PtpIo {
    val isZ8 get() = product == 0x0451
    val modelName get() = if (isZ8) "Z 8" else "D810"
    override val maxPacket = 512
    /** false: the camera can't send parts of files (older bodies) */
    var partialSupported = true

    // ---------------------------------------------------------------- state tests can look at / change
    class Prop(val code: Int, val type: Int, var value: Long, val enum: List<Long>? = null,
               val range: Triple<Long, Long, Long>? = null, val writable: Boolean = true, var str: String? = null)

    val props = LinkedHashMap<Int, Prop>()
    var hasCard = true
    var unplugged = false
    var busyOnce = 0
    var sessionOpen = false
    val card = LinkedHashMap<Long, Pair<String, ByteArray>>()
    val memory = ArrayList<Pair<String, ByteArray>>()
    private var nextHandle = 0x100L
    private var fileNo = 1
    val events = ArrayList<PtpEvent>()
    val opLog = ArrayList<Int>()
    var afFails = false
    var liveView = false
    var shotsTaken = 0

    init {
        fun p(code: Int, type: Int, v: Long, en: List<Long>? = null, r: Triple<Long, Long, Long>? = null, w: Boolean = true) {
            props[code] = Prop(code, type, v, en, r, w)
        }
        p(Ptp.DPC_BatteryLevel, Ptp.DTC_UINT8, 78, r = Triple(0, 100, 1), w = false)
        p(Ptp.DPC_ExposureIndex, Ptp.DTC_UINT16, 400, listOf(64L, 100, 200, 400, 800, 1600, 3200, 6400, 12800))
        p(Ptp.DPC_FNumber, Ptp.DTC_UINT16, 560, listOf(280L, 400, 560, 800, 1100, 1600))
        p(Ptp.DPC_ExposureTime, Ptp.DTC_UINT32, 80, listOf(40L, 80, 125, 250, 500, 1000, 10000, 0xFFFFFFFFL))
        p(Ptp.DPC_ExposureBiasCompensation, Ptp.DTC_INT16, 0, listOf(-1000L, -667, -333, 0, 333, 667, 1000))
        p(Ptp.DPC_WhiteBalance, Ptp.DTC_UINT16, 2, listOf(2L, 4, 5, 6, 7, 0x8010, 0x8011, 0x8012))
        p(Ptp.DPC_NIKON_WhiteBalanceColorTemperature, Ptp.DTC_UINT16, 5000, r = Triple(2500, 10000, 10))
        p(Ptp.DPC_CompressionSetting, Ptp.DTC_UINT8, if (isZ8) 12 else 7,
            if (isZ8) (0L..13L).toList() else listOf(0L, 1, 2, 4, 5, 6, 7))
        p(Ptp.DPC_ExposureMeteringMode, Ptp.DTC_UINT16, 2, listOf(2L, 3, 4))
        p(Ptp.DPC_FocusMode, Ptp.DTC_UINT16, 0x8010, listOf(1L, 0x8010, 0x8011))
        p(0xD054, Ptp.DTC_UINT8, 0, listOf(0L, 1))                                       // Auto ISO
        p(Ptp.DPC_NIKON_RecordingMedia, Ptp.DTC_UINT8, 0, listOf(0L, 1))
        p(Ptp.DPC_NIKON_ApplicationMode, Ptp.DTC_UINT8, 0, listOf(0L, 1))
        p(Ptp.DPC_NIKON_LiveViewProhibitCondition, Ptp.DTC_UINT32, 0, w = false)
        p(0xD0E0, Ptp.DTC_UINT8, 0, w = false)
        p(0xD200, Ptp.DTC_UINT8, 1, listOf(1L, 2, 3, 4))
        p(Ptp.DPC_NIKON_LiveViewImageZoomRatio, Ptp.DTC_UINT8, 0, listOf(0L, 2, 4, 6, 7))                                  // no name in libgphoto2
        props[0xD072] = Prop(0xD072, Ptp.DTC_STR, 0, str = "")                             // Artist
        if (isZ8) p(Ptp.DPC_NIKON_ImageReview, Ptp.DTC_UINT8, 1, listOf(0L, 1))
    }

    private val ops get() = listOf(
        Ptp.GetDeviceInfo, Ptp.OpenSession, Ptp.CloseSession, Ptp.GetStorageIDs, Ptp.GetStorageInfo,
        Ptp.GetObjectHandles, Ptp.GetObjectInfo, Ptp.GetObject, Ptp.GetPartialObject, Ptp.GetThumb, Ptp.DeleteObject, Ptp.InitiateCapture,
        Ptp.GetDevicePropDesc, Ptp.GetDevicePropValue, Ptp.SetDevicePropValue,
        Ptp.NIKON_AfDrive, Ptp.NIKON_ChangeCameraMode, Ptp.NIKON_DelImageSDRAM, Ptp.NIKON_GetEvent, Ptp.NIKON_DeviceReady,
        Ptp.NIKON_GetVendorPropCodes, Ptp.NIKON_StartLiveView, Ptp.NIKON_EndLiveView, Ptp.NIKON_GetLiveViewImg,
        Ptp.NIKON_ChangeAfArea, Ptp.NIKON_InitiateCaptureRecInMedia, Ptp.NIKON_GetEventEx,
    ).filter { partialSupported || it != Ptp.GetPartialObject }

    // ---------------------------------------------------------------- the camera's own buttons

    /** Someone presses the shutter on the camera body. */
    fun pressShutter() = synchronized(this) { take(props[Ptp.DPC_NIKON_RecordingMedia]!!.value == 1L) }

    private fun quality(): Pair<Boolean, Boolean> {   // (jpeg, raw)
        val q = props[Ptp.DPC_CompressionSetting]!!.value
        return if (isZ8) Pair(q != 7L && q != 6L, q >= 7) else Pair(q != 4L, q >= 4)
    }

    private fun take(toMemory: Boolean): Int {
        if (!toMemory && !hasCard) return Ptp.RC_StoreNotAvailable
        val (jpg, raw) = quality()
        val n = fileNo++
        shotsTaken++
        val jpeg = makeJpeg(n)
        val base = if (toMemory) "capt%04d".format(n) else "DSC_%04d".format(n)
        val files = ArrayList<Pair<String, ByteArray>>()
        if (raw) files.add("$base.NEF" to RawFile.makeTestNef(jpeg, if (n % 5 == 0) 6 else 1, rawPadding))
        if (jpg) files.add("$base.JPG" to jpeg)
        if (toMemory) {
            memory.addAll(files)
            events.add(PtpEvent(Ptp.EC_NIKON_ObjectAddedInSDRAM, 0xFFFF0001L))
        } else {
            for (f in files) {
                val h = nextHandle++
                card[h] = f
                events.add(PtpEvent(Ptp.EC_ObjectAdded, h))
            }
        }
        events.add(PtpEvent(Ptp.EC_CaptureComplete))
        busyOnce = 2
        return Ptp.RC_OK
    }

    // ---------------------------------------------------------------- USB pipe

    private val inBuf = ByteArrayOutputStream()
    private val outQ = ArrayDeque<ByteArray>()
    private var cur: ByteArray? = null
    private var curPos = 0
    private var waiting: IntArray? = null          // [op, tid, p1] of a command waiting for its data phase

    override fun send(b: ByteArray, off: Int, len: Int, timeoutMs: Int): Int = synchronized(this) {
        if (unplugged) return -1
        if (len == 0) return 0
        inBuf.write(b, off, len)
        while (true) {
            val all = inBuf.toByteArray()
            if (all.size < 12) break
            val r = PtpReader(all)
            val l = r.u32().toInt()
            if (all.size < l) break
            val type = r.u16(); val code = r.u16(); val tid = r.u32().toInt()
            val body = all.copyOfRange(12, l)
            inBuf.reset(); inBuf.write(all, l, all.size - l)
            if (type == 1) {
                val pr = PtpReader(body)
                val params = LongArray(body.size / 4) { pr.u32() }
                if (code == Ptp.SetDevicePropValue) waiting = intArrayOf(code, tid, params.getOrElse(0) { 0 }.toInt())
                else command(code, tid, params, null)
            } else if (type == 2) {
                val w = waiting ?: break
                waiting = null
                command(w[0], w[1], longArrayOf(w[2].toLong() and 0xFFFFFFFFL), body)
            }
        }
        len
    }

    override fun recv(b: ByteArray, off: Int, len: Int, timeoutMs: Int): Int = synchronized(this) {
        if (unplugged) return -1
        val c = cur ?: outQ.removeFirstOrNull()?.also { cur = it; curPos = 0 } ?: return -1
        val n = minOf(len, c.size - curPos)
        System.arraycopy(c, curPos, b, off, n)
        curPos += n
        if (curPos >= c.size) cur = null
        n
    }

    private fun reply(code: Int, tid: Int, op: Int, data: ByteArray?, vararg params: Long) {
        if (data != null) {
            val head = PtpWriter().u32(12L + data.size).u16(2).u16(op).u32(tid.toLong()).bytes()
            val whole = head + data
            outQ.addLast(whole)
            if (whole.size % maxPacket == 0) outQ.addLast(ByteArray(0))
        }
        val w = PtpWriter().u32(12L + 4 * params.size).u16(3).u16(code).u32(tid.toLong())
        params.forEach { w.u32(it) }
        outQ.addLast(w.bytes())
    }

    // ---------------------------------------------------------------- operations

    private fun memHandle(h: Long) = h == 0xFFFF0001L || h == 0L

    private fun file(h: Long): Pair<String, ByteArray>? = if (memHandle(h)) memory.firstOrNull() else card[h]

    private fun command(op: Int, tid: Int, p: LongArray, data: ByteArray?) {
        opLog.add(op)
        fun ok(d: ByteArray? = null) = reply(Ptp.RC_OK, tid, op, d)
        fun err(c: Int) = reply(c, tid, op, null)
        if (!sessionOpen && op != Ptp.GetDeviceInfo && op != Ptp.OpenSession) return err(Ptp.RC_SessionNotOpen)
        when (op) {
            Ptp.GetDeviceInfo -> {
                val w = PtpWriter().u16(100).u32(Ptp.VENDOR_NIKON.toLong()).u16(100).str("microsoft.com: 1.0").u16(0)
                w.u32(ops.size.toLong()); ops.forEach { w.u16(it) }
                val evs = listOf(Ptp.EC_ObjectAdded, Ptp.EC_DevicePropChanged, Ptp.EC_CaptureComplete, Ptp.EC_NIKON_ObjectAddedInSDRAM)
                w.u32(evs.size.toLong()); evs.forEach { w.u16(it) }
                val std = props.keys.filter { it < 0xD000 }
                w.u32(std.size.toLong()); std.forEach { w.u16(it) }
                w.u32(1); w.u16(Ptp.OFC_EXIF_JPEG)
                w.u32(2); w.u16(Ptp.OFC_EXIF_JPEG); w.u16(0x3000)
                w.str("Nikon Corporation").str(modelName).str("V1.10").str("3000123")
                ok(w.bytes())
            }
            Ptp.OpenSession -> if (sessionOpen) err(Ptp.RC_SessionAlreadyOpened) else { sessionOpen = true; ok() }
            Ptp.CloseSession -> { sessionOpen = false; ok() }
            Ptp.NIKON_GetVendorPropCodes -> {
                val v = props.keys.filter { it >= 0xD000 }
                val w = PtpWriter().u32(v.size.toLong()); v.forEach { w.u16(it) }; ok(w.bytes())
            }
            Ptp.GetDevicePropDesc -> {
                val pr = props[p[0].toInt()] ?: return err(Ptp.RC_DevicePropNotSupported)
                val w = PtpWriter().u16(pr.code).u16(pr.type).u8(if (pr.writable) 1 else 0)
                fun v(x: Long) { if (pr.type == Ptp.DTC_STR) w.str(pr.str ?: "") else w.value(pr.type, x) }
                v(pr.value); v(pr.value)
                when {
                    pr.range != null -> { w.u8(1); v(pr.range.first); v(pr.range.second); v(pr.range.third) }
                    pr.enum != null -> { w.u8(2); w.u16(pr.enum.size); pr.enum.forEach { v(it) } }
                    else -> w.u8(0)
                }
                ok(w.bytes())
            }
            Ptp.SetDevicePropValue -> {
                val pr = props[p[0].toInt()] ?: return err(Ptp.RC_DevicePropNotSupported)
                if (!pr.writable) return err(Ptp.RC_GeneralError)
                if (pr.type == Ptp.DTC_STR) { pr.str = PtpReader(data!!).str(); return ok() }
                val raw = PtpReader(data!!).value(pr.type) as Long
                val v = if (pr.type == Ptp.DTC_UINT32) raw and 0xFFFFFFFFL else raw
                if (pr.enum != null && v !in pr.enum) return err(Ptp.RC_InvalidDevicePropValue)
                if (pr.range != null && (v < pr.range.first || v > pr.range.second)) return err(Ptp.RC_InvalidDevicePropValue)
                pr.value = v
                events.add(PtpEvent(Ptp.EC_DevicePropChanged, pr.code.toLong()))
                ok()
            }
            Ptp.NIKON_GetEventEx -> {
                val w = PtpWriter().u16(events.size).u16(0)
                events.forEach { w.u16(it.code).u16(1).u32(it.p1) }
                events.clear(); ok(w.bytes())
            }
            Ptp.NIKON_GetEvent -> {
                val w = PtpWriter().u16(events.size)
                events.forEach { w.u16(it.code).u32(it.p1) }
                events.clear(); ok(w.bytes())
            }
            Ptp.NIKON_DeviceReady -> if (busyOnce > 0) { busyOnce--; err(Ptp.RC_DeviceBusy) } else ok()
            Ptp.NIKON_InitiateCaptureRecInMedia -> {
                val mem = p.getOrElse(1) { 0 } == 1L || props[Ptp.DPC_NIKON_RecordingMedia]!!.value == 1L
                err(take(mem))
            }
            Ptp.InitiateCapture -> err(take(props[Ptp.DPC_NIKON_RecordingMedia]!!.value == 1L))
            Ptp.NIKON_AfDrive -> { if (afFails) busyOnce = 0; ok() }
            Ptp.NIKON_ChangeCameraMode -> ok()
            Ptp.GetStorageIDs -> {
                val w = PtpWriter().u32(1).u32(if (hasCard) 0x00010001 else 0x00010000); ok(w.bytes())
            }
            Ptp.GetStorageInfo -> {
                if (!hasCard) return err(Ptp.RC_StoreNotAvailable)
                ok(PtpWriter().u16(4).u16(2).u16(0).u64(64_000_000_000L).u64(41_500_000_000L).u32(1234)
                    .str("SD").str("NIKON " + modelName).bytes())
            }
            Ptp.GetObjectInfo -> {
                val f = file(p[0]) ?: return err(Ptp.RC_InvalidObjectHandle)
                val jpeg = f.first.endsWith(".JPG")
                val w = PtpWriter().u32(if (memHandle(p[0])) 0 else 0x00010001).u16(if (jpeg) Ptp.OFC_EXIF_JPEG else 0x3000).u16(0)
                    .u32(f.second.size.toLong()).u16(Ptp.OFC_EXIF_JPEG).u32(0).u32(160).u32(120)
                    .u32(6000).u32(4000).u32(24).u32(0).u16(0).u32(0).u32(0)
                    .str(f.first).str("20261214T120000").str("20261214T120000").str("")
                ok(w.bytes())
            }
            Ptp.GetObject -> { val f = file(p[0]) ?: return err(Ptp.RC_InvalidObjectHandle); ok(f.second) }
            Ptp.GetPartialObject -> {
                val f = file(p[0]) ?: return err(Ptp.RC_InvalidObjectHandle)
                val start = p[1].toInt().coerceAtMost(f.second.size)
                val end = (start + p[2].toInt()).coerceAtMost(f.second.size)
                reply(Ptp.RC_OK, tid, op, f.second.copyOfRange(start, end), (end - start).toLong())
            }
            Ptp.DeleteObject, Ptp.NIKON_DelImageSDRAM -> {
                if (memHandle(p[0])) { if (memory.isEmpty()) return err(Ptp.RC_InvalidObjectHandle); memory.removeAt(0); ok() }
                else if (card.remove(p[0]) != null) ok() else err(Ptp.RC_InvalidObjectHandle)
            }
            Ptp.GetThumb -> err(Ptp.RC_GeneralError)
            Ptp.NIKON_StartLiveView -> { liveView = true; ok() }
            Ptp.NIKON_EndLiveView -> { liveView = false; ok() }
            Ptp.NIKON_GetLiveViewImg -> {
                if (!liveView) return err(Ptp.RC_NIKON_NotLiveView)
                val head = ByteArray(384)
                fun be(o: Int, v: Int) { head[o] = (v shr 8).toByte(); head[o + 1] = v.toByte() }
                be(8, 640); be(10, 424); be(12, 6000); be(14, 4000); be(24, 600); be(26, 400); be(28, 3000); be(30, 2000)
                head[48] = 2
                ok(head + makeJpeg(0))
            }
            Ptp.NIKON_ChangeAfArea -> ok()
            else -> err(Ptp.RC_OperationNotSupported)
        }
    }

    override fun close() {}
}
