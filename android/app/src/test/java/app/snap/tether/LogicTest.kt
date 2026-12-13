package app.snap.tether

import app.snap.tether.store.Names
import app.snap.tether.store.Xmp
import app.snap.tether.wireless.TgParse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Calendar

class LogicTest {
    // the stand-in device's markup (packaging/tests/fake_tethergallery/server.py)
    private fun snippet(idx: Int, name: String, like: String = "neutral") =
        "<div class=\"thumbnailbox\" indexNumber=\"$idx\" like=\"$like\" fname=\"$name\">" +
            "<a class=\"thumbnailclick\" indexNumber=\"$idx\" prevIndex=\"${idx - 1}\" img_path=\"images/$name\" alt=\"$name\">" +
            "<img class=\"thumbnailimages\" src=\"images/$name\"></a></div>\n"

    @Test fun parsesTetherGalleryList() {
        val items = TgParse.parseItems(snippet(2, "DSC_0002.JPG", "like") + snippet(1, "DSC_0001.JPG"))
        assertEquals(setOf(1, 2), items.keys)
        assertEquals("DSC_0002.JPG", items[2]!!.name)
        assertEquals("images/DSC_0002.JPG", items[2]!!.path)
        assertEquals("like", items[2]!!.like)
        assertEquals("neutral", items[1]!!.like)
    }

    @Test fun parsesOddMarkup() {
        // attributes on different tags, single quotes, escaped names, a resources/ placeholder path
        val s = "<div indexNumber='7' like='REJECT'><a indexnumber=\"7\" img_path=\"resources/wait.gif\" alt=\"A&amp;B.jpg\"></a></div>" +
            "<div indexNumber=\"x\" fname=\"no.jpg\"></div>"
        val items = TgParse.parseItems(s)
        assertEquals(setOf(7), items.keys)
        assertEquals("A&B.jpg", items[7]!!.name)
        assertEquals("images/A&B.jpg", items[7]!!.path)
        assertEquals("reject", items[7]!!.like)
        assertTrue(TgParse.parseItems("").isEmpty())
        assertTrue(TgParse.parseItems(null).isEmpty())
    }

    @Test fun recognisesPages() {
        assertTrue(TgParse.looksLikeTetherGallery("<title>TetherGallery</title>"))
        assertTrue(TgParse.looksLikeTetherGallery("fetch('cgi-bin/get_images.py?id=3')"))
        assertFalse(TgParse.looksLikeTetherGallery("<title>Router</title>"))
        assertTrue(TgParse.looksLikeInstaTether("<script src=\"/socket.io/socket.io.js\">"))
    }

    @Test fun parsesAddresses() {
        assertEquals("192.168.8.1" to 8000, TgParse.parseAddress("192.168.8.1:8000"))
        assertEquals("192.168.8.1" to 8000, TgParse.parseAddress(" http://192.168.8.1:8000/index.html "))
        assertEquals("192.168.8.1" to null, TgParse.parseAddress("192.168.8.1"))
        assertEquals("device.local" to 5000, TgParse.parseAddress("device.local:5000/x?y"))
        assertEquals("" to null, TgParse.parseAddress("   "))
        assertEquals("10.0.2.2" to null, TgParse.parseAddress("10.0.2.2:99999"))
    }

    @Test fun completeJpegs() {
        val full = ByteArray(5000).also { it[0] = 0xFF.toByte(); it[1] = 0xD8.toByte(); it[4998] = 0xFF.toByte(); it[4999] = 0xD9.toByte() }
        assertTrue(TgParse.isCompleteJpeg(full))
        val padded = full.copyOf(6000)                         // zero padding after EOI is fine
        assertTrue(TgParse.isCompleteJpeg(padded))
        val cut = full.copyOf(3000)
        assertFalse(TgParse.isCompleteJpeg(cut))
        assertFalse(TgParse.isCompleteJpeg(ByteArray(10)))
        assertTrue(TgParse.isJpeg("DSC_0001.JPG") && TgParse.isJpeg("a.jpeg") && !TgParse.isJpeg("DSC_0001.NEF"))
    }

    /** A small JPEG-shaped file: SOI, APP0 (JFIF), APP1 (Exif), DQT, SOS, data, EOI. */
    private fun fakeJpeg(): ByteArray {
        val o = java.io.ByteArrayOutputStream()
        fun seg(m: Int, body: ByteArray) { o.write(0xFF); o.write(m); o.write((body.size + 2) shr 8); o.write((body.size + 2) and 0xFF); o.write(body) }
        o.write(0xFF); o.write(0xD8)
        seg(0xE0, "JFIF\u0000\u0001\u0001\u0000\u0000\u0001\u0000\u0001\u0000\u0000".toByteArray(Charsets.ISO_8859_1))
        seg(0xE1, "Exif\u0000\u0000MM\u0000*".toByteArray(Charsets.ISO_8859_1) + ByteArray(200) { 7 })
        seg(0xDB, ByteArray(65) { 1 })
        seg(0xDA, ByteArray(10) { 2 })
        o.write(ByteArray(3000) { 3 })
        o.write(0xFF); o.write(0xD9)
        return o.toByteArray()
    }

    @Test fun starsIntoTheJpeg() {
        val orig = fakeJpeg()
        assertNull(Xmp.readRating(orig))
        val p = Xmp.place(orig, 3)
        assertEquals(3, Xmp.readRating(p.bytes))
        assertEquals(orig.size + 2 + 2 + 29 + Xmp.PACKET_LEN, p.bytes.size)
        // the Exif block stays first, the XMP block comes right after it, the picture data is unchanged
        val exifAt = 2 + 2 + 2 + 14
        assertEquals(0xE1, p.bytes[exifAt + 1].toInt() and 0xFF)
        assertTrue(String(p.bytes, exifAt + 4, 4, Charsets.ISO_8859_1) == "Exif")
        assertTrue(p.bytes.copyOfRange(p.bytes.size - 3002, p.bytes.size).contentEquals(orig.copyOfRange(orig.size - 3002, orig.size)))
        // a new rating in place: same length, same position
        val b = p.bytes.copyOf()
        System.arraycopy(Xmp.packet(1), 0, b, p.offset, p.length)
        assertEquals(1, Xmp.readRating(b))
        assertEquals(p.offset, Xmp.findPacket(b))
        System.arraycopy(Xmp.packet(0), 0, b, p.offset, p.length)
        assertEquals(0, Xmp.readRating(b))
        // placing again replaces the old block instead of adding a second one
        val again = Xmp.place(b, 4)
        assertEquals(p.bytes.size, again.bytes.size)
        assertEquals(4, Xmp.readRating(again.bytes))
        assertEquals(Xmp.PACKET_LEN, Xmp.packet(2).size)
    }

    /** With a real camera-style JPEG at SNAP_SAMPLE_JPEG: write a 4-star copy for exiftool to read. */
    @Test fun realJpegForExiftool() {
        val src = System.getenv("SNAP_SAMPLE_JPEG") ?: return
        val placed = Xmp.place(java.io.File(src).readBytes(), 2)
        val b = placed.bytes
        System.arraycopy(Xmp.packet(4), 0, b, placed.offset, placed.length)      // as a later rating does
        java.io.File(System.getenv("SNAP_SAMPLE_OUT") ?: "$src.rated.jpg").writeBytes(b)
    }

    @Test fun sessionAndFileNames() {
        val c = Calendar.getInstance().apply { set(2026, 11, 12, 17, 58, 0) }
        assertEquals("Snap Session 2026-12-12 175800", Names.sessionName(Names.DEFAULT_PATTERN, "", c.time))
        assertEquals("Gala 2026-12-12", Names.sessionName("{job} {date}", "Gala", c.time))
        assertEquals("2026-12-12", Names.sessionName("{job} {date}", "", c.time))
        assertEquals("a-b 175800", Names.sessionName("a/b {time}", "", c.time))
        assertEquals("Snap Session 2026-12-12 175800", Names.sessionName("   ", "", c.time))
        assertEquals("JOB_DSC_0001.JPG", Names.withPrefix("JOB", "DSC_0001.JPG"))
        assertEquals("JOB-DSC_0001.JPG", Names.withPrefix("JOB-", "DSC_0001.JPG"))
        assertEquals("DSC_0001.JPG", Names.withPrefix("", "DSC_0001.JPG"))
        val taken = setOf("DSC_0001.JPG", "DSC_0001_2.JPG")
        assertEquals("DSC_0001_3.JPG", Names.unique("DSC_0001.JPG") { it in taken })
        assertEquals("DSC_0002.JPG", Names.unique("DSC_0002.JPG") { it in taken })
    }

    @Test fun reportsHideNames() {
        val t = "saved DSC_0001.JPG to /storage/emulated/0/Pictures/Snap/Gala Day 2/x.jpg (ok)\n" +
            "uri content://media/external/images/media/12\nfolder Snap Session 2026-12-12 175800 done\n" +
            "custom Wedding Smith 2026 here\nvoltage 3.87V fine"
        val r = Names.scrub(t, listOf("Wedding Smith 2026"))
        assertFalse(r, r.contains("DSC_0001") || r.contains("Gala") || r.contains("x.jpg") || r.contains("media/12"))
        assertFalse(r, r.contains("Snap Session 2026") || r.contains("Wedding Smith"))
        assertTrue(r, r.contains("3.87V fine") && r.contains("[file name]") && r.contains("[folder name]"))
    }
}
