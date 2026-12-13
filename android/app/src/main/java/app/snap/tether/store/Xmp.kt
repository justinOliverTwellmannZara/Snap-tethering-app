package app.snap.tether.store

/**
 * Star ratings inside the JPEG, as standard XMP (xmp:Rating), which Photo Mechanic,
 * Lightroom, Bridge and Capture One read.
 *
 * The first time a shot is rated, an XMP block with spare room is put into the file
 * (one rewrite). After that a new rating only overwrites the packet in place: same
 * length, same position -- see [packet].
 */
object Xmp {
    const val PACKET_LEN = 2048
    private val HEADER = "http://ns.adobe.com/xap/1.0/\u0000".toByteArray(Charsets.ISO_8859_1)

    /** Where the XMP packet sits in a file, so a later rating can be written in place. */
    data class Placed(val bytes: ByteArray, val offset: Int, val length: Int)

    /** A packet of exactly [length] bytes with this rating. */
    fun packet(rating: Int, length: Int = PACKET_LEN): ByteArray {
        val r = rating.coerceIn(0, 5)
        val head = "<?xpacket begin=\"﻿\" id=\"W5M0MpCehiHzreSzNTczkc9d\"?>\n" +
            "<x:xmpmeta xmlns:x=\"adobe:ns:meta/\" x:xmptk=\"Snap\">\n" +
            " <rdf:RDF xmlns:rdf=\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\">\n" +
            "  <rdf:Description rdf:about=\"\" xmlns:xmp=\"http://ns.adobe.com/xap/1.0/\" xmp:Rating=\"$r\"/>\n" +
            " </rdf:RDF>\n</x:xmpmeta>\n"
        val tail = "<?xpacket end=\"w\"?>"
        val h = head.toByteArray(Charsets.UTF_8)
        val t = tail.toByteArray(Charsets.UTF_8)
        require(h.size + t.size < length)
        val out = ByteArray(length) { ' '.code.toByte() }
        System.arraycopy(h, 0, out, 0, h.size)
        for (i in h.size until length - t.size step 100) out[i] = '\n'.code.toByte()
        System.arraycopy(t, 0, out, length - t.size, t.size)
        return out
    }

    /** The JPEG with Snap's XMP packet (rating set). An XMP block already in the file
     *  is replaced (its other contents are not kept: camera JPEGs don't carry any). */
    fun place(jpeg: ByteArray, rating: Int): Placed {
        require(jpeg.size > 4 && jpeg[0] == 0xFF.toByte() && jpeg[1] == 0xD8.toByte()) { "not a JPEG" }
        val pkt = packet(rating)
        val segLen = 2 + HEADER.size + pkt.size
        // walk the leading segments: keep APP0 / APP1 (Exif) first, drop an old XMP APP1
        var pos = 2
        var insertAt = 2
        val keep = java.io.ByteArrayOutputStream(jpeg.size + segLen + 4)
        keep.write(jpeg, 0, 2)
        var removed = false
        while (pos + 4 <= jpeg.size && jpeg[pos] == 0xFF.toByte()) {
            val marker = jpeg[pos + 1].toInt() and 0xFF
            if (marker == 0xD8 || marker == 0x01 || marker in 0xD0..0xD7) { pos += 2; continue }
            if (marker == 0xDA || marker == 0xD9) break
            val len = ((jpeg[pos + 2].toInt() and 0xFF) shl 8) or (jpeg[pos + 3].toInt() and 0xFF)
            if (len < 2 || pos + 2 + len > jpeg.size) break
            val isApp = marker in 0xE0..0xEF
            if (!isApp) break
            val isXmp = marker == 0xE1 && startsWith(jpeg, pos + 4, HEADER)
            if (!isXmp) keep.write(jpeg, pos, 2 + len) else removed = true
            pos += 2 + len
            if (!isXmp && (marker == 0xE0 || marker == 0xE1)) insertAt = keep.size()
        }
        val lead = keep.toByteArray()
        val out = java.io.ByteArrayOutputStream(jpeg.size + segLen + 4)
        out.write(lead, 0, insertAt)
        out.write(0xFF); out.write(0xE1)
        out.write(segLen shr 8); out.write(segLen and 0xFF)
        out.write(HEADER)
        val offset = out.size()
        out.write(pkt)
        out.write(lead, insertAt, lead.size - insertAt)
        out.write(jpeg, pos, jpeg.size - pos)
        if (removed) { /* replaced the old packet */ }
        return Placed(out.toByteArray(), offset, pkt.size)
    }

    /** The rating in a file's XMP, or null when it has none. */
    fun readRating(jpeg: ByteArray): Int? {
        val i = indexOf(jpeg, HEADER)
        if (i < 0) return null
        val text = String(jpeg, i, minOf(jpeg.size - i, 65535), Charsets.UTF_8)
        val m = Regex("""xmp:Rating\s*=\s*["'](-?\d+)["']|<xmp:Rating>(-?\d+)</xmp:Rating>""").find(text) ?: return null
        return (m.groups[1]?.value ?: m.groups[2]?.value)?.toIntOrNull()
    }

    /** Where Snap's packet is in a file it wrote before (offset of "<?xpacket"), or -1. */
    fun findPacket(jpeg: ByteArray): Int {
        val i = indexOf(jpeg, HEADER)
        if (i < 0) return -1
        val start = i + HEADER.size
        val begin = "<?xpacket begin".toByteArray(Charsets.ISO_8859_1)
        if (!startsWith(jpeg, start, begin)) return -1
        // the segment must be exactly our size for an in-place write
        val segLen = ((jpeg[i - 2].toInt() and 0xFF) shl 8) or (jpeg[i - 1].toInt() and 0xFF)
        return if (segLen == 2 + HEADER.size + PACKET_LEN) start else -1
    }

    private fun startsWith(b: ByteArray, at: Int, p: ByteArray): Boolean {
        if (at < 0 || at + p.size > b.size) return false
        for (k in p.indices) if (b[at + k] != p[k]) return false
        return true
    }

    private fun indexOf(b: ByteArray, p: ByteArray): Int {
        val limit = minOf(b.size - p.size, 1 shl 20)        // metadata sits at the start
        outer@ for (i in 0..limit) {
            for (k in p.indices) if (b[i + k] != p[k]) continue@outer
            return i
        }
        return -1
    }
}
