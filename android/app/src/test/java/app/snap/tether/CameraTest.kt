package app.snap.tether

import app.snap.tether.camera.NikonCamera
import app.snap.tether.camera.NikonSettings
import app.snap.tether.camera.Ptp
import app.snap.tether.camera.PtpError
import app.snap.tether.camera.PtpSession
import app.snap.tether.camera.RawFile
import app.snap.tether.camera.SimNikon
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.RandomAccessFile

/** The camera layer against a simulated D810 / Z8 speaking real PTP over a fake USB pipe. */
class CameraTest {
    private val sample by lazy { javaClass.classLoader!!.getResourceAsStream("sample.jpg")!!.readBytes() }
    /** A real JPEG, different for each shot (bytes after the end marker). */
    private fun jpeg(n: Int): ByteArray = sample + ByteArray(n) { n.toByte() }

    private val db by lazy { NikonSettings(File("src/main/assets/nikon_settings.json").readText()) }

    private fun open(product: Int = 0x0436, sim: SimNikon = SimNikon(product, ::jpeg)): Pair<SimNikon, NikonCamera> {
        val cam = NikonCamera(PtpSession(sim), product, db) { println(it) }
        cam.open()
        return sim to cam
    }

    @Test fun identifiesTheCamera() {
        val (_, cam) = open()
        assertEquals("D810", cam.model)
        assertTrue(cam.info.isNikon)
        assertTrue(cam.has(Ptp.DPC_NIKON_RecordingMedia))   // came from the vendor property list
    }

    @Test fun settingsReadAsOnTheMac() {
        val (_, cam) = open()
        val v = cam.readSettings().associateBy { it.def.name }
        assertEquals("400", v["iso"]!!.current)
        assertEquals("f/5.6", v["f-number"]!!.current)
        assertEquals("1/125", v["shutterspeed"]!!.current)
        assertTrue(v["shutterspeed"]!!.choices.any { it.label == "Bulb" })
        assertEquals("Automatic", v["whitebalance"]!!.current)
        assertTrue(v["whitebalance"]!!.choices.any { it.label == "Cloudy" })
        assertEquals("NEF+Fine", v["imagequality"]!!.current)
        assertEquals("0", v["exposurecompensation"]!!.current)
        assertTrue(v["exposurecompensation"]!!.choices.any { it.label == "+0.3" })
        assertEquals("78%", v["batterylevel"]!!.current)
        assertFalse(v["batterylevel"]!!.writable)
        assertEquals("AF-S", v["focusmode"]!!.current)
        assertEquals("Off", v["autoiso"]!!.current)
        assertEquals("Card", v["recordingmedia"]!!.current)
        // color temperature has no libgphoto2 name: shown raw, as the Mac does
        assertEquals("5000", v["d01e"]!!.current)
        assertEquals(2500.0..10000.0, v["d01e"]!!.range)
        assertTrue(v.containsKey("d200"))
        assertTrue(v.containsKey("artist"))
    }

    @Test fun changingSettings() {
        val (sim, cam) = open()
        cam.set(Ptp.DPC_ExposureIndex, 800L)
        assertEquals(800L, sim.props[Ptp.DPC_ExposureIndex]!!.value)
        cam.set(Ptp.DPC_ExposureBiasCompensation, -667L)
        assertEquals(-667L, sim.props[Ptp.DPC_ExposureBiasCompensation]!!.value)
        cam.set(Ptp.DPC_ExposureTime, 0xFFFFFFFFL)
        assertEquals(0xFFFFFFFFL, sim.props[Ptp.DPC_ExposureTime]!!.value)
        cam.set(0xD072, "Someone")
        assertEquals("Someone", sim.props[0xD072]!!.str)
        try { cam.set(Ptp.DPC_ExposureIndex, 123L); fail() } catch (e: PtpError) { assertEquals(Ptp.RC_InvalidDevicePropValue, e.code) }
        val ev = cam.events()
        assertTrue(ev.any { it.code == Ptp.EC_DevicePropChanged && it.p1 == Ptp.DPC_ExposureIndex.toLong() })
    }

    @Test fun shootToCardJpegAndRaw() {
        val (sim, cam) = open()
        cam.capture(toMemory = false)
        val added = cam.events().filter { it.code == Ptp.EC_ObjectAdded }
        assertEquals(2, added.size)
        val infos = added.map { cam.objectInfo(it.p1) }
        assertEquals(listOf("DSC_0001.NEF", "DSC_0001.JPG"), infos.map { it.filename })
        assertTrue(infos[1].isJpeg); assertTrue(infos[0].isRaw)
        val j = cam.read(added[1].p1)
        assertArrayEquals(sim.card[added[1].p1]!!.second, j)
        // RAW stays on the card; its built-in JPEG can be read without copying it
        val pv = cam.previewFromRaw(added[0].p1, infos[0].size)!!
        assertArrayEquals(j, pv)
        // ...and the whole RAW in 4 MB pieces
        val out = ByteArrayOutputStream()
        var off = 0L
        while (off < infos[0].size) { val b = cam.readPart(added[0].p1, off, minOf(4L shl 20, infos[0].size - off))!!; out.write(b); off += b.size }
        assertArrayEquals(sim.card[added[0].p1]!!.second, out.toByteArray())
    }

    @Test fun rawOnlyPortraitPreviewIsUpright() {
        val (sim, cam) = open()
        sim.props[Ptp.DPC_CompressionSetting]!!.value = 4      // NEF only
        repeat(5) { cam.capture(false) }
        val added = cam.events().filter { it.code == Ptp.EC_ObjectAdded }
        assertEquals(5, added.size)
        val pv = cam.previewFromRaw(added[4].p1, cam.objectInfo(added[4].p1).size)!!
        assertEquals(0xE1, pv[3].toInt() and 0xFF)           // orientation block added (shot 5 is portrait)
        assertEquals(6, pv[31].toInt())
    }

    @Test fun bigTransferStreamsAndEndsOnPacketBoundary() {
        val (sim, cam) = open()
        // data container exactly 40 USB packets long: the camera sends an empty packet after it
        sim.card[0x900L] = "DSC_0900.JPG" to ByteArray(512 * 40 - 12) { (it % 251).toByte() }
        assertArrayEquals(sim.card[0x900L]!!.second, cam.read(0x900L))
        // a 6 MB file streamed
        sim.card[0x901L] = "DSC_0901.NEF" to ByteArray(6 * 1024 * 1024 + 7) { (it % 13).toByte() }
        val out = ByteArrayOutputStream()
        var last = 0L
        cam.download(0x901L, PtpSession.StreamSink(out) { d, _ -> last = d })
        assertEquals(6L * 1024 * 1024 + 7, last)
        assertArrayEquals(sim.card[0x901L]!!.second, out.toByteArray())
        // the session still works afterwards
        assertEquals("D810", cam.model)
        assertNotNull(cam.desc(Ptp.DPC_ExposureIndex))
    }

    @Test fun shootStraightToTheTablet() {
        val (sim, cam) = open()
        sim.hasCard = false
        try { cam.capture(false); fail() } catch (e: PtpError) { assertEquals(Ptp.RC_StoreNotAvailable, e.code) }
        cam.set(Ptp.DPC_NIKON_RecordingMedia, 1L)
        cam.capture(toMemory = true)
        assertTrue(cam.events().any { it.code == Ptp.EC_NIKON_ObjectAddedInSDRAM })
        val got = ArrayList<String>()
        while (true) {
            val oi = try { cam.objectInfo(0xFFFF0001L) } catch (e: PtpError) { break }
            got.add(oi.filename)
            assertEquals(oi.size.toInt(), cam.read(0xFFFF0001L).size)
            cam.deleteFromMemory(0xFFFF0001L)
        }
        assertEquals(listOf("capt0001.NEF", "capt0001.JPG"), got)
        assertTrue(sim.memory.isEmpty())
        assertTrue(cam.storageIds().isEmpty())
    }

    @Test fun z8UsesItsOwnTables() {
        val (_, cam) = open(0x0451)
        assertEquals("Z 8", cam.model)
        val v = cam.readSettings().associateBy { it.def.name }
        assertEquals("NEF+Fine", v["imagequality"]!!.current)
        assertTrue(v["imagequality"]!!.choices.any { it.label == "NEF+Fine*" })
        assertEquals("On", v["imagereview"]!!.current)
    }

    @Test fun storageAndBattery() {
        val (_, cam) = open()
        val ids = cam.storageIds()
        assertEquals(1, ids.size)
        val si = cam.storageInfo(ids[0])!!
        assertEquals(41_500_000_000L, si.freeBytes)
        assertEquals(78, NikonSettings.batteryPercent(cam.desc(Ptp.DPC_BatteryLevel)!!))
        assertTrue(cam.autofocus())
    }

    @Test fun formats() {
        assertEquals("1/250", NikonSettings.expTime(40))
        assertEquals("1\"", NikonSettings.expTime(10000))
        assertEquals("2.5\"", NikonSettings.expTime(25000))
        assertEquals("Bulb", NikonSettings.expTime(0xFFFFFFFFL))
        assertEquals("1/8000", NikonSettings.nikonShutter((1L shl 16) or 8000))
        assertEquals("30\"", NikonSettings.nikonShutter((30L shl 16) or 1))
        assertEquals("+0.7", NikonSettings.ev(0.667))
        assertEquals("-1.0", NikonSettings.ev(-1.0))
    }

    @Test fun starsGoIntoTheNef() {
        val j = jpeg(3)
        val nef = RawFile.makeTestNef(j, 6, 10_000)
        val f = File.createTempFile("snap", ".nef"); f.writeBytes(nef)
        RandomAccessFile(f, "rw").channel.use { ch ->
            val at = RawFile.writeRating(ch, 3)
            assertEquals(3, RawFile.readRating(f.readBytes()))
            RawFile.writeRating(ch, 1, at)
        }
        val after = f.readBytes()
        assertEquals(1, RawFile.readRating(after))
        // the picture and the RAW data are untouched; the embedded JPEG is still found
        assertArrayEquals(nef.copyOfRange(100, nef.size), after.copyOfRange(100, nef.size))
        val found = RawFile.findJpeg(after)!!
        assertArrayEquals(j, after.copyOfRange(found.start.toInt(), (found.start + found.length).toInt()))
        assertNull(RawFile.readRating(nef))
        // exiftool reads it too, where installed
        val et = listOf("/usr/bin/exiftool", "/usr/local/bin/exiftool").firstOrNull { File(it).exists() }
        if (et != null) {
            val p = ProcessBuilder(et, "-s3", "-XMP:Rating", f.path).redirectErrorStream(true).start()
            assertEquals("1", p.inputStream.bufferedReader().readText().trim())
        }
        f.delete()
    }
}
