package app.snap.tether.camera

import app.snap.tether.store.Xmp
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.channels.FileChannel

/**
 * NEF files (TIFF inside): the camera's own JPEG inside them (to show RAW-only
 * shots without decoding the RAW), and a star rating written into the file.
 */
object RawFile {
    private const val JPEG_START = 0x0201
    private const val JPEG_LENGTH = 0x0202
    private const val STRIP_OFFSETS = 0x0111
    private const val STRIP_COUNTS = 0x0117
    private const val COMPRESSION = 0x0103
    private const val SUB_IFDS = 0x014A
    private const val EXIF_IFD = 0x8769
    private const val ORIENTATION = 0x0112
    private const val XMP_TAG = 0x02BC
    private val TYPE_SIZE = mapOf(1 to 1, 2 to 1, 3 to 2, 4 to 4, 5 to 8, 6 to 1, 7 to 1, 8 to 2, 9 to 4, 10 to 8, 11 to 4, 12 to 8, 13 to 4)

    fun isRawName(name: String) = name.substringAfterLast('.', "").uppercase() in setOf("NEF", "NRW")

    /** The embedded JPEG's place in the file, and the shot's orientation. */
    data class Found(val start: Long, val length: Long, val orientation: Int)

    private class Tiff(val d: ByteArray) {
        val order: ByteOrder? = when {
            d.size < 8 -> null
            d[0] == 'I'.code.toByte() && d[1] == 'I'.code.toByte() -> ByteOrder.LITTLE_ENDIAN
            d[0] == 'M'.code.toByte() && d[1] == 'M'.code.toByte() -> ByteOrder.BIG_ENDIAN
            else -> null
        }
        private val bb = ByteBuffer.wrap(d).order(order ?: ByteOrder.LITTLE_ENDIAN)
        fun u16(at: Int) = bb.getShort(at).toInt() and 0xFFFF
        fun u32(at: Int) = bb.getInt(at).toLong() and 0xFFFFFFFFL
        val ok get() = order != null && u16(2) == 42
    }

    /** Every IFD as tag -> integer values (only what fits in [data], which may be just the start of the file). */
    private fun ifds(data: ByteArray): List<Map<Int, List<Long>>> {
        val t = Tiff(data)
        if (!t.ok) return emptyList()
        val out = ArrayList<Map<Int, List<Long>>>()
        val todo = ArrayDeque<Long>().apply { add(t.u32(4)) }
        val seen = HashSet<Long>()
        while (todo.isNotEmpty() && seen.size < 64) {
            val off = todo.removeFirst()
            if (off in seen || off <= 0 || off + 2 > data.size) continue
            seen.add(off)
            val o = off.toInt()
            val n = t.u16(o)
            if (n > 1000 || o + 2 + n * 12 + 4 > data.size) continue
            val e = HashMap<Int, List<Long>>()
            for (i in 0 until n) {
                val p = o + 2 + i * 12
                val tag = t.u16(p); val typ = t.u16(p + 2); val count = t.u32(p + 4)
                if (typ !in setOf(3, 4, 13) || count == 0L || count > 256) continue
                val size = (TYPE_SIZE[typ] ?: 0) * count.toInt()
                val vp = if (size <= 4) p + 8 else t.u32(p + 8).toInt()
                if (vp < 0 || vp + size > data.size) continue
                e[tag] = List(count.toInt()) { k -> if (typ == 3) t.u16(vp + 2 * k).toLong() else t.u32(vp + 4 * k) }
            }
            out.add(e)
            (e[SUB_IFDS].orEmpty() + e[EXIF_IFD].orEmpty()).forEach { todo.add(it) }
            val next = t.u32(o + 2 + n * 12)
            if (next != 0L) todo.add(next)
        }
        return out
    }

    /** The largest JPEG inside a NEF. [data] can be just the file's start (the TIFF
     *  directories are there); [fileLength] is the whole file's size. */
    fun findJpeg(data: ByteArray, fileLength: Long = data.size.toLong()): Found? {
        var best: Pair<Long, Long>? = null
        var orientation = 0
        for (ifd in ifds(data)) {
            if (orientation == 0) ifd[ORIENTATION]?.firstOrNull()?.let { orientation = it.toInt() }
            val spans = ArrayList<Pair<Long, Long>>()
            val s = ifd[JPEG_START]; val l = ifd[JPEG_LENGTH]
            if (s != null && l != null) spans.add(s[0] to l[0])
            val so = ifd[STRIP_OFFSETS]; val sc = ifd[STRIP_COUNTS]
            if ((ifd[COMPRESSION]?.firstOrNull() ?: 0L) in setOf(6L, 7L) && so != null && sc != null && so.size == 1)
                spans.add(so[0] to sc[0])
            for ((start, len) in spans) {
                if (len <= 1000 || start + len > fileLength) continue
                if (start + 2 <= data.size && !(data[start.toInt()] == 0xFF.toByte() && data[start.toInt() + 1] == 0xD8.toByte())) continue
                if (best == null || len > best.second) best = start to len
            }
        }
        return best?.let { Found(it.first, it.second, orientation) }
    }

    /** The camera's JPEG from a whole NEF, upright-tagged. */
    fun previewJpeg(nef: ByteArray): ByteArray? {
        val f = findJpeg(nef) ?: return null
        return withOrientation(nef.copyOfRange(f.start.toInt(), (f.start + f.length).toInt()), f.orientation)
    }

    /** The embedded JPEG has no rotation of its own (the NEF has it): add a tiny EXIF block that says it. */
    fun withOrientation(jpeg: ByteArray, orientation: Int): ByteArray {
        if (orientation <= 1 || orientation > 8 || jpeg.size < 4 || jpeg[0] != 0xFF.toByte() || jpeg[1] != 0xD8.toByte()) return jpeg
        if (jpeg[2] == 0xFF.toByte() && jpeg[3] == 0xE1.toByte() && String(jpeg, 6, 4, Charsets.ISO_8859_1) == "Exif") return jpeg
        val tiff = byteArrayOf(
            'M'.code.toByte(), 'M'.code.toByte(), 0, 42, 0, 0, 0, 8,
            0, 1,                                   // one entry
            0x01, 0x12, 0, 3, 0, 0, 0, 1, 0, orientation.toByte(), 0, 0,
            0, 0, 0, 0,                             // no next IFD
        )
        val body = "Exif\u0000\u0000".toByteArray(Charsets.ISO_8859_1) + tiff
        val len = body.size + 2
        return byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0xE1.toByte(), (len shr 8).toByte(), len.toByte()) +
            body + jpeg.copyOfRange(2, jpeg.size)
    }

    // ------------------------------------------------------------------ rating

    /**
     * Writes a star rating into a NEF as an XMP packet (TIFF tag 0x02BC in the first
     * directory) -- where Photo Mechanic, Lightroom and Bridge look for it. The packet
     * goes at the end of the file; the first directory is copied there too with the
     * new entry added (TIFF offsets elsewhere stay valid, so the RAW data is untouched).
     * Returns the packet's offset, so later ratings are written in place.
     */
    fun writeRating(ch: FileChannel, rating: Int, knownOffset: Long = -1, reader: FileChannel = ch): Long {
        val packet = Xmp.packet(rating)
        if (knownOffset >= 0) {
            ch.write(ByteBuffer.wrap(packet), knownOffset)
            return knownOffset
        }
        val head = ByteBuffer.allocate(8)
        reader.read(head, 0)
        val t = Tiff(head.array())
        require(t.ok) { "not a TIFF-based RAW" }
        val order = t.order!!
        val ifd0 = t.u32(4)
        val nb = ByteBuffer.allocate(2).order(order); reader.read(nb, ifd0); val n = nb.getShort(0).toInt() and 0xFFFF
        require(n in 1..1000)
        val dir = ByteBuffer.allocate(n * 12 + 4).order(order); reader.read(dir, ifd0 + 2)
        val entries = (0 until n).map { i -> ByteArray(12).also { System.arraycopy(dir.array(), i * 12, it, 0, 12) } }
        val next = dir.getInt(n * 12)
        fun tagOf(e: ByteArray) = ByteBuffer.wrap(e).order(order).getShort(0).toInt() and 0xFFFF

        // packet at the (4-byte aligned) end of the file
        var end = ch.size()
        val pad = ((4 - end % 4) % 4).toInt()
        if (pad > 0) { ch.write(ByteBuffer.wrap(ByteArray(pad)), end); end += pad }
        val packetAt = end
        ch.write(ByteBuffer.wrap(packet), packetAt)
        end += packet.size

        val entry = ByteBuffer.allocate(12).order(order)
            .putShort(XMP_TAG.toShort()).putShort(1).putInt(packet.size).putInt(packetAt.toInt()).array()
        val existing = entries.indexOfFirst { tagOf(it) == XMP_TAG }
        if (existing >= 0) {
            // patch that entry where it is
            ch.write(ByteBuffer.wrap(entry), ifd0 + 2 + existing * 12)
        } else {
            val all = (entries + entry).sortedBy { tagOf(it) }
            val nd = ByteBuffer.allocate(2 + all.size * 12 + 4).order(order)
            nd.putShort(all.size.toShort()); all.forEach { nd.put(it) }; nd.putInt(next)
            val dirAt = end
            ch.write(ByteBuffer.wrap(nd.array()), dirAt)
            ch.write(ByteBuffer.allocate(4).order(order).putInt(0, dirAt.toInt()), 4)
        }
        ch.force(true)
        return packetAt
    }

    /** The rating in a NEF's XMP packet (0x02BC), or null. */
    fun readRating(data: ByteArray): Int? {
        val t = Tiff(data)
        if (!t.ok) return null
        val o = t.u32(4).toInt()
        if (o + 2 > data.size) return null
        val n = t.u16(o)
        for (i in 0 until n) {
            val p = o + 2 + i * 12
            if (p + 12 > data.size) return null
            if (t.u16(p) == XMP_TAG) {
                val len = t.u32(p + 4).toInt(); val at = t.u32(p + 8).toInt()
                if (at + len > data.size) return null
                val text = String(data, at, len, Charsets.UTF_8)
                return Regex("""xmp:Rating\s*=\s*["'](-?\d+)["']""").find(text)?.groupValues?.get(1)?.toIntOrNull()
            }
        }
        return null
    }

    /** A tiny NEF-shaped file for tests: IFD0 (orientation) -> SubIFD with a JPEG, then fake RAW bytes. */
    fun makeTestNef(jpeg: ByteArray, orientation: Int = 1, rawPadding: Int = 4096): ByteArray {
        val bb = ByteBuffer.allocate(8 + 2 + 2 * 12 + 4 + 2 + 2 * 12 + 4 + rawPadding + jpeg.size).order(ByteOrder.LITTLE_ENDIAN)
        val ifd0 = 8; val sub = ifd0 + 2 + 24 + 4; val jpegAt = sub + 2 + 24 + 4 + rawPadding
        bb.put('I'.code.toByte()).put('I'.code.toByte()).putShort(42).putInt(ifd0)
        bb.putShort(2)
        bb.putShort(ORIENTATION.toShort()).putShort(3).putInt(1).putShort(orientation.toShort()).putShort(0)
        bb.putShort(SUB_IFDS.toShort()).putShort(4).putInt(1).putInt(sub)
        bb.putInt(0)
        bb.putShort(2)
        bb.putShort(JPEG_START.toShort()).putShort(4).putInt(1).putInt(jpegAt)
        bb.putShort(JPEG_LENGTH.toShort()).putShort(4).putInt(1).putInt(jpeg.size)
        bb.putInt(0)
        bb.put(ByteArray(rawPadding) { (it * 7).toByte() })
        bb.put(jpeg)
        return bb.array()
    }
}
