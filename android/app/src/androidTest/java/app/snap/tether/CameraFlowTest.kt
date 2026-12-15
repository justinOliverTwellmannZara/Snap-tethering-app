package app.snap.tether

import android.content.ContentValues
import android.graphics.Bitmap
import android.net.Uri
import android.provider.MediaStore
import android.view.KeyEvent
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.click
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import app.snap.tether.camera.AndroidLinks
import app.snap.tether.camera.Ptp
import app.snap.tether.camera.RawFile
import app.snap.tether.camera.Tether
import app.snap.tether.store.Xmp
import app.snap.tether.store.Settings
import app.snap.tether.ui.reportText
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/**
 * A camera on the USB cable: a simulated D810 (and Z8) that speaks PTP like the real one,
 * driven through the real screens. Screenshots go to Download/snaptest/.
 */
@RunWith(AndroidJUnit4::class)
class CameraFlowTest {
    @get:Rule val rule = createAndroidComposeRule<MainActivity>()

    private val inst = InstrumentationRegistry.getInstrumentation()
    private val app get() = inst.targetContext.applicationContext as SnapApp
    private val sim get() = SimHooks.sim!!
    private var step = 50

    private fun shot(name: String) {
        rule.waitForIdle()
        Thread.sleep(700)
        val bmp = inst.uiAutomation.takeScreenshot() ?: return
        val cr = inst.targetContext.contentResolver
        val v = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, "%02d-cam-%s.png".format(++step, name))
            put(MediaStore.Downloads.MIME_TYPE, "image/png")
            put(MediaStore.Downloads.RELATIVE_PATH, "Download/snaptest/")
        }
        val uri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v) ?: return
        cr.openOutputStream(uri)!!.use { bmp.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    private fun saveCopy(name: String, bytes: ByteArray) {
        val cr = inst.targetContext.contentResolver
        val v = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, name)
            put(MediaStore.Downloads.RELATIVE_PATH, "Download/snaptest/")
        }
        val uri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v) ?: return
        cr.openOutputStream(uri)!!.use { it.write(bytes) }
    }

    private fun waitFor(what: String, ms: Long = 30_000, cond: () -> Boolean) {
        try {
            rule.waitUntil(ms) { cond() }
        } catch (e: Throwable) {
            shot("FAILED-$what")
            throw AssertionError("waited ${ms / 1000} s for: $what (camera: ${app.tether.state.value.phase}; log:\n" +
                app.tether.logText().lines().takeLast(25).joinToString("\n") + ")", e)
        }
    }

    private fun tag(t: String): SemanticsNodeInteraction = rule.onNodeWithTag(t, useUnmergedTree = true)
    private fun tap(t: String) { tag(t).performSemanticsAction(SemanticsActions.OnClick); rule.waitForIdle() }
    private fun tapText(t: String) {
        rule.onNode(hasText(t), useUnmergedTree = false).performSemanticsAction(SemanticsActions.OnClick); rule.waitForIdle()
    }
    private fun value(name: String): String? = runCatching {
        val cfg = rule.onNodeWithTag("value_$name", useUnmergedTree = true).fetchSemanticsNode().config
        cfg[androidx.compose.ui.semantics.SemanticsProperties.Text].joinToString("") { it.text }
    }.getOrNull()

    private fun shots() = app.store.current.shots
    private fun bytesOf(uri: String) = inst.targetContext.contentResolver.openInputStream(Uri.parse(uri))!!.use { it.readBytes() }
    private fun cam() = app.tether.state.value

    @After fun putBack() {
        SimHooks.unplug()
        app.tether.linkFactory = AndroidLinks(app)
        app.settings.resetAll()
    }

    @Test
    fun cableTethering() {
        app.wireless.disconnect()
        app.settings.resetAll()
        app.settings.update { it.copy(lcdReview = false) }        // RAW copies start 3 s after a shot
        runBlocking { app.store.newSession() }
        rule.waitForIdle()

        // plug in a D810
        SimHooks.plugIn(app, 0x0436)
        waitFor("connected") { cam().connected && cam().quick.isNotEmpty() }
        waitFor("camera pane shown") { app.settings.now.paneTab == "camera" }
        tag("camState").assertTextEquals("Connected")
        waitFor("battery and card") { cam().battery == 78 && cam().shotsLeft == 1234L }
        assertEquals("Application Mode 1 set, as Capture One does", 1L, sim.props[Ptp.DPC_NIKON_ApplicationMode]!!.value)
        shot("connected")

        // the main settings, finger-sized: step ISO up, pick a white balance, type a color temperature
        assertEquals("400", value("iso"))
        tap("next_iso")
        waitFor("ISO 800") { sim.props[Ptp.DPC_ExposureIndex]!!.value == 800L && value("iso") == "800" }
        tap("prev_shutterspeed")
        waitFor("1/250") { value("shutterspeed") == "1/250" }
        tap("open_whitebalance")
        waitFor("picker open") { runCatching { tag("picker").assertExists(); true }.getOrDefault(false) }
        shot("white-balance-picker")
        tapText("Cloudy")
        waitFor("Cloudy") { sim.props[Ptp.DPC_WhiteBalance]!!.value == 0x8010L && value("whitebalance") == "Cloudy" }
        openPicker("d01e")
        tap("step_100")
        waitFor("5100 K") { sim.props[0xD01E]!!.value == 5100L }
        openPicker("d01e")
        tag("rangeText").performTextClearance(); tag("rangeText").performTextInput("3205")
        tap("rangeSet")
        waitFor("3200 K") { sim.props[0xD01E]!!.value == 3200L && value("d01e") == "3200" }
        shot("settings-changed")

        // SAVE TO: BOTH -- shoot from the tablet: the JPEG comes at once, the RAW once shooting pauses
        assertEquals("both", cam().saveTo)
        tap("shoot")
        waitFor("first shot in") { shots().size == 1 }
        val first = shots()[0]
        assertTrue(first.name, first.name.startsWith("DSC_0001") && first.name.endsWith(".JPG"))
        assertArrayEquals(sim.card.values.first { it.first == "DSC_0001.JPG" }.second, bytesOf(first.uri))
        shot("first-shot")
        waitFor("its RAW copied", 40_000) { shots()[0].rawUri != null }
        val nef = bytesOf(shots()[0].rawUri!!)
        assertArrayEquals(sim.card.values.first { it.first == "DSC_0001.NEF" }.second, nef)
        assertEquals("DSC_0001.NEF", shots()[0].rawName)
        // stars go into the JPEG and into the RAW
        tap("star3")
        waitFor("3 stars") { shots()[0].rating == 3 }
        assertEquals(3, Xmp.readRating(bytesOf(shots()[0].uri)))
        assertEquals(3, RawFile.readRating(bytesOf(shots()[0].rawUri!!)))
        assertNotNull("the picture is still inside the RAW", RawFile.findJpeg(bytesOf(shots()[0].rawUri!!)))
        saveCopy("rated-3-stars.nef", bytesOf(shots()[0].rawUri!!))

        // the camera's own shutter button
        sim.pressShutter()
        waitFor("camera-button shot in") { shots().size == 2 }
        // the tablet's volume button
        inst.sendKeyDownUpSync(KeyEvent.KEYCODE_VOLUME_DOWN)
        waitFor("volume-button shot in") { shots().size == 3 && sim.shotsTaken == 3 }

        // SAVE TO: CARD -- JPEGs only; RAWs of starred shots on request
        tap("saveTo_card")
        waitFor("card mode") { cam().saveTo == "card" }
        tap("shoot")
        waitFor("4th shot") { shots().size == 4 }
        tap("shoot")
        waitFor("5th shot") { shots().size == 5 }
        Thread.sleep(4500)
        assertNull("SAVE TO CARD leaves RAWs on the card", shots()[3].rawUri)
        assertNotNull(shots()[3].card)
        tap("thumb4")
        tap("star2")
        waitFor("shot 5 rated") { shots()[4].rating == 2 }
        waitFor("COPY RATED RAWS counts rated shots without RAWs") {
            rule.onAllNodes(hasText("COPY RATED RAWS (", substring = true)).fetchSemanticsNodes().isNotEmpty()
        }
        shot("card-mode-rated")
        tap("copyRated")
        waitFor("rated RAW copied") { shots()[4].rawUri != null }
        assertEquals(2, RawFile.readRating(bytesOf(shots()[4].rawUri!!)))
        assertNull("unrated stays on the card", shots()[3].rawUri)

        // RAW only: shown from the JPEG inside the RAW, without copying the RAW
        sim.props[Ptp.DPC_CompressionSetting]!!.value = 4
        tap("shoot")
        waitFor("RAW-only shot shown") { shots().size == 6 }
        val ro = shots()[5]
        assertFalse(ro.jpegSaved)
        assertNull(ro.rawUri)
        assertTrue(ro.name, ro.name.endsWith(".NEF"))
        assertTrue("picture shown", bytesOf(ro.uri).size > 10_000)
        shot("raw-only")

        // SAVE TO: TABLET with no card in the camera
        sim.props[Ptp.DPC_CompressionSetting]!!.value = 7
        sim.hasCard = false
        app.tether.send(Tether.Cmd.Refresh)
        waitFor("no card shown") { cam().noCard }
        tap("saveTo_tablet")
        waitFor("tablet mode") { cam().saveTo == "tablet" && sim.props[Ptp.DPC_NIKON_RecordingMedia]!!.value == 1L }
        tap("shoot")
        waitFor("shot straight from the camera's memory", 40_000) { shots().size == 7 && shots()[6].rawUri != null }
        val mem = shots()[6]
        assertEquals("SNAP_0001.JPG", mem.name)
        assertEquals("SNAP_0001.NEF", mem.rawName)
        assertTrue("camera memory emptied", sim.memory.isEmpty())
        shot("tablet-mode")

        // live view: the picture, the focus point, tap to move it, zoom
        tap("liveView")
        waitFor("live picture") { app.tether.live.value != null && cam().live == "on" }
        shot("live-view")
        val afBefore = sim.opLog.count { it == Ptp.NIKON_AfDrive }
        tag("liveImage").performTouchInput { click(center) }
        waitFor("focus point moved, then focused (AF ON TAP)") {
            sim.opLog.contains(Ptp.NIKON_ChangeAfArea) && sim.opLog.count { it == Ptp.NIKON_AfDrive } == afBefore + 1
        }
        tap("lvAfOnTap")
        waitFor("AF ON TAP off") { !app.settings.now.lvAfOnTap }
        val moves = sim.opLog.count { it == Ptp.NIKON_ChangeAfArea }
        tag("liveImage").performTouchInput { click(topLeft + androidx.compose.ui.geometry.Offset(width * 0.2f, height * 0.3f)) }
        waitFor("moved without focusing") { sim.opLog.count { it == Ptp.NIKON_ChangeAfArea } == moves + 1 }
        Thread.sleep(500)
        assertEquals(afBefore + 1, sim.opLog.count { it == Ptp.NIKON_AfDrive })
        tap("lvAf")
        waitFor("AF button") { sim.opLog.count { it == Ptp.NIKON_AfDrive } == afBefore + 2 }
        tap("lvGrid")
        waitFor("grid on") { app.settings.now.lvGrid }
        tap("lvShoot")
        waitFor("shot from live view") { shots().size == 8 }
        tap("zoom_100%")
        waitFor("zoomed to 100%") { sim.props[Ptp.DPC_NIKON_LiveViewImageZoomRatio]!!.value == 6L }
        shot("live-view-100")
        tap("zoom_Entire Display")
        tap("lvClose")
        waitFor("live view off") { cam().live == "off" && !sim.liveView }

        // bracket: 3 shots on exposure compensation (-1, 0, +1), then put back
        val n = shots().size
        tap("bracket")
        tap("bp_ev"); tap("bn_3"); tap("bs_1")
        shot("bracket-dialog")
        tap("bracketGo")
        waitFor("3 bracketed shots", 60_000) { shots().size == n + 3 }
        val names = shots().takeLast(3).map { it.name }
        assertEquals("each bracketed shot its own name: $names", 3, names.toSet().size)
        assertTrue(names.toString(), shots().takeLast(3).all { it.rawUri != null })
        waitFor("compensation put back") { cam().bracket.isEmpty() && sim.props[Ptp.DPC_ExposureBiasCompensation]!!.value == 0L }

        // All camera settings: find one, change it
        tap("allSettings")
        waitFor("all settings read") { cam().all != null && cam().all!!.size > 15 }
        shot("all-settings")
        tag("findSetting").performTextInput("artist")
        rule.waitForIdle()
        tap("open_artist")
        waitFor("text picker") { runCatching { tag("textValue").assertExists(); true }.getOrDefault(false) }
        tag("textValue").performTextClearance(); tag("textValue").performTextInput("Snap Test")
        tap("textSet")
        waitFor("artist set") { sim.props[0xD072]!!.str == "Snap Test" }
        // managed settings are shown locked
        tag("findSetting").performTextClearance(); tag("findSetting").performTextInput("recording")
        rule.waitForIdle()
        tag("setting_recordingmedia").assertExists()
        tap("allBack")

        // disconnect and connect again from the pane
        tap("camDisconnect")
        waitFor("disconnected") { cam().phase == Tether.Phase.FOUND }
        Thread.sleep(2500)
        assertEquals("stays disconnected until asked", Tether.Phase.FOUND, cam().phase)
        tap("camConnect")
        waitFor("connected again") { cam().connected && cam().quick.isNotEmpty() }

        // Settings: the camera section
        tap("paneSettings")
        waitFor("settings open") { runCatching { tag("camSettingsState").assertExists(); true }.getOrDefault(false) }
        shot("settings-camera")
        tap("volumeSwitch")
        waitFor("volume shutter off") { !app.settings.now.volumeShutter }
        val taken = sim.shotsTaken
        inst.sendKeyDownUpSync(KeyEvent.KEYCODE_VOLUME_DOWN)
        Thread.sleep(1000)
        assertEquals("volume buttons off: no shot", taken, sim.shotsTaken)
        tap("volumeSwitch")
        waitFor("volume shutter on") { app.settings.now.volumeShutter }
        tap("camAutoSwitch"); waitFor("auto-connect off") { !app.settings.now.cameraAutoConnect }
        tap("camAutoSwitch"); waitFor("auto-connect on") { app.settings.now.cameraAutoConnect }
        tap("reviewSwitch"); waitFor("review on") { app.settings.now.lcdReview }
        tap("reviewSwitch"); waitFor("review off") { !app.settings.now.lcdReview }
        tap("quick_autoiso")
        waitFor("Auto ISO off the pane") { "autoiso" !in app.settings.now.quick }
        tap("quick_d200")
        waitFor("an unnamed setting on the pane") { "d200" in app.settings.now.quick }
        tap("settingsBack")
        waitFor("pane updated") { cam().quick.none { it.def.name == "autoiso" } }
        waitFor("it's on the pane") { cam().quick.any { it.def.name == "d200" } }
        tag("setting_autoiso").assertDoesNotExist()
        tap("paneSettings")
        tap("quickReset")
        waitFor("main settings back") { app.settings.now.quick == Settings.DEFAULT_QUICK }
        tap("settingsBack")

        // unplugged and back
        SimHooks.unplug()
        waitFor("lost") { cam().phase == Tether.Phase.LOST || cam().phase == Tether.Phase.NONE }
        shot("unplugged")
        SimHooks.plugIn(app, 0x0451)
        waitFor("Z 8 connected") { cam().connected && cam().model == "Z 8" && cam().quick.isNotEmpty() }
        waitFor("Z 8 tables") { value("imagequality") == "NEF+Fine" }
        shot("z8")

        // the report has camera messages and no file names
        val report = reportText(inst.targetContext, app)
        assertTrue(report, report.contains("--- camera messages ---"))
        assertFalse(report, report.contains("DSC_0001") || report.contains("SNAP_0001"))
        assertTrue(report.contains("shot #1"))
    }

    private fun openPicker(name: String) {
        tap("open_$name")
        waitFor("picker for $name") { runCatching { tag("picker").assertExists(); true }.getOrDefault(false) }
    }
}
