package app.snap.tether.camera

import java.io.ByteArrayOutputStream

/**
 * PTP (ISO 15740) as Nikon cameras speak it over USB: the codes Snap uses and the
 * data structures the camera sends. Codes and layouts as in libgphoto2's
 * camlibs/ptp2/ptp.h and ptp-pack.c.
 */
object Ptp {
    // operations
    const val GetDeviceInfo = 0x1001
    const val OpenSession = 0x1002
    const val CloseSession = 0x1003
    const val GetStorageIDs = 0x1004
    const val GetStorageInfo = 0x1005
    const val GetObjectHandles = 0x1007
    const val GetObjectInfo = 0x1008
    const val GetObject = 0x1009
    const val GetThumb = 0x100A
    const val DeleteObject = 0x100B
    const val InitiateCapture = 0x100E
    const val GetDevicePropDesc = 0x1014
    const val GetDevicePropValue = 0x1015
    const val SetDevicePropValue = 0x1016
    const val GetPartialObject = 0x101B

    // Nikon operations
    const val NIKON_InitiateCaptureRecInSdram = 0x90C0
    const val NIKON_AfDrive = 0x90C1
    const val NIKON_ChangeCameraMode = 0x90C2
    const val NIKON_DelImageSDRAM = 0x90C3
    const val NIKON_GetLargeThumb = 0x90C4
    const val NIKON_GetEvent = 0x90C7
    const val NIKON_DeviceReady = 0x90C8
    const val NIKON_GetVendorPropCodes = 0x90CA
    const val NIKON_AfCaptureSDRAM = 0x90CB
    const val NIKON_StartLiveView = 0x9201
    const val NIKON_EndLiveView = 0x9202
    const val NIKON_GetLiveViewImg = 0x9203
    const val NIKON_MfDrive = 0x9204
    const val NIKON_ChangeAfArea = 0x9205
    const val NIKON_InitiateCaptureRecInMedia = 0x9207
    const val NIKON_GetEventEx = 0x941C
    const val NIKON_ChangeApplicationMode = 0x9435

    // responses
    const val RC_OK = 0x2001
    const val RC_GeneralError = 0x2002
    const val RC_SessionNotOpen = 0x2003
    const val RC_OperationNotSupported = 0x2005
    const val RC_InvalidObjectHandle = 0x2009
    const val RC_DevicePropNotSupported = 0x200A
    const val RC_StoreFull = 0x200C
    const val RC_StoreNotAvailable = 0x2013
    const val RC_DeviceBusy = 0x2019
    const val RC_InvalidDevicePropValue = 0x201C
    const val RC_ParameterNotSupported = 0x2006
    const val RC_SessionAlreadyOpened = 0x201E
    const val RC_NIKON_OutOfFocus = 0xA002
    const val RC_NIKON_InvalidStatus = 0xA004
    const val RC_NIKON_NotLiveView = 0xA00B
    const val RC_NIKON_Bulb_Release_Busy = 0xA200
    const val RC_NIKON_Silent_Release_Busy = 0xA201
    const val RC_NIKON_0xA207 = 0xA207

    // events
    const val EC_ObjectAdded = 0x4002
    const val EC_ObjectRemoved = 0x4003
    const val EC_DevicePropChanged = 0x4006
    const val EC_StoreFull = 0x400A
    const val EC_StorageInfoChanged = 0x400C
    const val EC_CaptureComplete = 0x400D
    const val EC_NIKON_ObjectAddedInSDRAM = 0xC101
    const val EC_NIKON_CaptureCompleteRecInSdram = 0xC102

    // properties
    const val DPC_BatteryLevel = 0x5001
    const val DPC_ImageSize = 0x5003
    const val DPC_CompressionSetting = 0x5004
    const val DPC_WhiteBalance = 0x5005
    const val DPC_FNumber = 0x5007
    const val DPC_FocusMode = 0x500A
    const val DPC_ExposureMeteringMode = 0x500B
    const val DPC_ExposureTime = 0x500D
    const val DPC_ExposureProgramMode = 0x500E
    const val DPC_ExposureIndex = 0x500F
    const val DPC_ExposureBiasCompensation = 0x5010
    const val DPC_StillCaptureMode = 0x5013
    const val DPC_FocusMeteringMode = 0x501C
    const val DPC_NIKON_WhiteBalanceColorTemperature = 0xD01E
    const val DPC_NIKON_ImageReview = 0xD165
    const val DPC_NIKON_RecordingMedia = 0xD10B
    const val DPC_NIKON_LiveViewStatus = 0xD1A2
    const val DPC_NIKON_LiveViewImageZoomRatio = 0xD1A3
    const val DPC_NIKON_LiveViewProhibitCondition = 0xD1A4
    const val DPC_NIKON_ApplicationMode = 0xD1F0
    const val DPC_NIKON_ExposureTime = 0xD100

    // object formats
    const val OFC_Association = 0x3001
    const val OFC_EXIF_JPEG = 0x3801
    const val OFC_TIFF = 0x380D

    // data types
    const val DTC_INT8 = 0x0001
    const val DTC_UINT8 = 0x0002
    const val DTC_INT16 = 0x0003
    const val DTC_UINT16 = 0x0004
    const val DTC_INT32 = 0x0005
    const val DTC_UINT32 = 0x0006
    const val DTC_INT64 = 0x0007
    const val DTC_UINT64 = 0x0008
    const val DTC_INT128 = 0x0009
    const val DTC_UINT128 = 0x000A
    const val DTC_ARRAY_MASK = 0x4000
    const val DTC_STR = 0xFFFF

    const val VENDOR_NIKON = 0x0000000A
    const val SDRAM_OBJECT = 0xFFFF0001L.toInt()

    fun dtypeName(t: Int) = when (t) {
        DTC_INT8 -> "int8"; DTC_UINT8 -> "uint8"; DTC_INT16 -> "int16"; DTC_UINT16 -> "uint16"
        DTC_INT32 -> "int32"; DTC_UINT32 -> "uint32"; DTC_INT64 -> "int64"; DTC_UINT64 -> "uint64"
        DTC_STR -> "str"; else -> "0x%04x".format(t)
    }

    fun hex(v: Int) = "0x%04X".format(v)
}

class PtpError(val code: Int, op: Int = 0) :
    Exception("PTP ${Ptp.hex(code)}" + (if (op != 0) " on ${Ptp.hex(op)}" else ""))

/** Little-endian reader over a PTP data block. */
class PtpReader(val b: ByteArray, var pos: Int = 0) {
    val left get() = b.size - pos
    fun u8(): Int = b[pos++].toInt() and 0xFF
    fun i8(): Int = b[pos++].toInt()
    fun u16(): Int { val v = (b[pos].toInt() and 0xFF) or ((b[pos + 1].toInt() and 0xFF) shl 8); pos += 2; return v }
    fun i16(): Int = u16().toShort().toInt()
    fun u32(): Long { val v = (u16().toLong()) or (u16().toLong() shl 16); return v }
    fun i32(): Int = u32().toInt()
    fun u64(): Long { val lo = u32(); val hi = u32(); return lo or (hi shl 32) }

    /** PTP string: count of UTF-16 units (including the terminating 0), then the units. */
    fun str(): String {
        if (left < 1) return ""
        val n = u8()
        if (n == 0) return ""
        val sb = StringBuilder()
        for (i in 0 until n) {
            if (left < 2) break
            val c = u16()
            if (c != 0) sb.append(c.toChar())
        }
        return sb.toString()
    }

    fun u16Array(): List<Int> { val n = u32().toInt(); return List(n.coerceAtMost(left / 2)) { u16() } }
    fun u32Array(): List<Long> { val n = u32().toInt(); return List(n.coerceAtMost(left / 4)) { u32() } }

    /** A value of a property's data type (numbers as Long, strings as String, arrays as List). */
    fun value(type: Int): Any = when (type) {
        Ptp.DTC_INT8 -> i8().toLong()
        Ptp.DTC_UINT8 -> u8().toLong()
        Ptp.DTC_INT16 -> i16().toLong()
        Ptp.DTC_UINT16 -> u16().toLong()
        Ptp.DTC_INT32 -> i32().toLong()
        Ptp.DTC_UINT32 -> u32()
        Ptp.DTC_INT64, Ptp.DTC_UINT64 -> u64()
        Ptp.DTC_INT128, Ptp.DTC_UINT128 -> { val lo = u64(); u64(); lo }
        Ptp.DTC_STR -> str()
        else -> if (type and Ptp.DTC_ARRAY_MASK != 0) {
            val n = u32().toInt()
            List(n.coerceAtMost(left)) { value(type and Ptp.DTC_ARRAY_MASK.inv()) }
        } else throw PtpError(Ptp.RC_GeneralError)
    }
}

/** Little-endian writer for data sent to the camera. */
class PtpWriter {
    private val o = ByteArrayOutputStream()
    fun u8(v: Int) = apply { o.write(v and 0xFF) }
    fun u16(v: Int) = apply { u8(v); u8(v shr 8) }
    fun u32(v: Long) = apply { u16(v.toInt()); u16((v shr 16).toInt()) }
    fun u64(v: Long) = apply { u32(v and 0xFFFFFFFFL); u32(v ushr 32) }
    fun str(s: String) = apply {
        if (s.isEmpty()) { u8(0); return@apply }
        u8(s.length + 1); s.forEach { u16(it.code) }; u16(0)
    }

    fun value(type: Int, v: Any) = apply {
        when (type) {
            Ptp.DTC_INT8, Ptp.DTC_UINT8 -> u8((v as Number).toInt())
            Ptp.DTC_INT16, Ptp.DTC_UINT16 -> u16((v as Number).toInt())
            Ptp.DTC_INT32, Ptp.DTC_UINT32 -> u32((v as Number).toLong())
            Ptp.DTC_INT64, Ptp.DTC_UINT64 -> u64((v as Number).toLong())
            Ptp.DTC_STR -> str(v.toString())
            else -> throw PtpError(Ptp.RC_InvalidDevicePropValue)
        }
    }

    fun bytes(): ByteArray = o.toByteArray()
}

data class DeviceInfo(
    val standardVersion: Int,
    val vendorExtensionId: Long,
    val vendorExtensionDesc: String,
    val operations: Set<Int>,
    val events: Set<Int>,
    val properties: Set<Int>,
    val manufacturer: String,
    val model: String,
    val deviceVersion: String,
    val serial: String,
) {
    val isNikon get() = vendorExtensionId == Ptp.VENDOR_NIKON.toLong() || manufacturer.contains("Nikon", true)
    fun supports(op: Int) = op in operations

    companion object {
        fun parse(b: ByteArray): DeviceInfo {
            val r = PtpReader(b)
            val std = r.u16()
            val vext = r.u32()
            r.u16()
            val vdesc = r.str()
            r.u16()                                   // functional mode
            val ops = r.u16Array().toSet()
            val evs = r.u16Array().toSet()
            val props = r.u16Array().toSet()
            r.u16Array(); r.u16Array()                // capture / image formats
            return DeviceInfo(std, vext, vdesc, ops, evs, props, r.str(), r.str(), r.str(), r.str())
        }
    }
}

data class StorageInfo(
    val type: Int, val access: Int, val maxCapacity: Long, val freeBytes: Long, val freeImages: Long,
    val description: String, val label: String,
) {
    companion object {
        fun parse(b: ByteArray): StorageInfo {
            val r = PtpReader(b)
            val type = r.u16(); r.u16(); val access = r.u16()
            val max = r.u64(); val free = r.u64(); val freeImg = r.u32()
            return StorageInfo(type, access, max, free, freeImg, r.str(), r.str())
        }
    }
}

data class ObjectInfo(
    val storageId: Long, val format: Int, val size: Long, val width: Long, val height: Long,
    val parent: Long, val filename: String, val captureDate: String,
) {
    val isFolder get() = format == Ptp.OFC_Association
    val isJpeg get() = format == Ptp.OFC_EXIF_JPEG || filename.endsWith(".JPG", true) || filename.endsWith(".JPEG", true)
    val isRaw get() = filename.endsWith(".NEF", true) || filename.endsWith(".NRW", true) ||
        (format != Ptp.OFC_EXIF_JPEG && format != Ptp.OFC_Association && format != Ptp.OFC_TIFF && filename.isEmpty())

    companion object {
        fun parse(b: ByteArray): ObjectInfo {
            val r = PtpReader(b)
            val storage = r.u32(); val fmt = r.u16(); r.u16(); val size = r.u32()
            r.u16(); r.u32(); r.u32(); r.u32()        // thumb format, size, w, h
            val w = r.u32(); val h = r.u32(); r.u32()  // image w, h, bit depth
            val parent = r.u32(); r.u16(); r.u32(); r.u32()
            val name = r.str(); val date = r.str()
            return ObjectInfo(storage, fmt, size, w, h, parent, name, date)
        }
    }
}

/** A camera setting as the camera describes it: type, current value, allowed values. */
data class PropDesc(
    val code: Int,
    val type: Int,
    val writable: Boolean,
    val current: Any,
    val enumValues: List<Any>?,           // form 2
    val range: Triple<Long, Long, Long>?, // form 1: min, max, step
) {
    companion object {
        fun parse(b: ByteArray): PropDesc {
            val r = PtpReader(b)
            val code = r.u16(); val type = r.u16(); val getset = r.u8()
            r.value(type)                              // factory default
            val cur = r.value(type)
            var en: List<Any>? = null
            var range: Triple<Long, Long, Long>? = null
            if (r.left >= 1) {
                when (r.u8()) {
                    1 -> range = Triple(r.value(type) as Long, r.value(type) as Long, r.value(type) as Long)
                    2 -> { val n = r.u16(); en = List(n) { r.value(type) } }
                }
            }
            return PropDesc(code, type, getset == 1, cur, en, range)
        }
    }
}

/** One event from the camera. */
data class PtpEvent(val code: Int, val p1: Long = 0, val p2: Long = 0, val p3: Long = 0)

object NikonEvents {
    /** GetEvent (0x90C7): u16 count, then (u16 code, u32 param) each. */
    fun parse(b: ByteArray): List<PtpEvent> {
        if (b.size < 2) return emptyList()
        val r = PtpReader(b)
        val n = r.u16()
        if (n > (b.size - 2) / 6) return emptyList()
        return List(n) { PtpEvent(r.u16(), r.u32()) }
    }

    /** GetEventEx (0x941C): u16 count, u16 pad, then (u16 code, u16 nparams, nparams * u32). */
    fun parseEx(b: ByteArray): List<PtpEvent> {
        if (b.size < 4) return emptyList()
        val r = PtpReader(b)
        val n = r.u16(); r.u16()
        val out = ArrayList<PtpEvent>()
        for (i in 0 until n) {
            if (r.left < 4) break
            val code = r.u16(); val np = r.u16()
            if (np > 5 || r.left < np * 4) break
            val ps = LongArray(5); for (k in 0 until np) ps[k] = r.u32()
            out.add(PtpEvent(code, ps[0], ps[1], ps[2]))
        }
        return out
    }
}
