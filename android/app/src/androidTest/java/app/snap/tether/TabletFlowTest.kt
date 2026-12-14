package app.snap.tether

import android.content.ClipboardManager
import android.content.ContentValues
import android.graphics.Bitmap
import android.net.Uri
import android.provider.MediaStore
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.click
import androidx.compose.ui.test.doubleClick
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.swipeUp
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTouchInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import app.snap.tether.store.Xmp
import app.snap.tether.ui.reportText
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.HttpURLConnection
import java.net.URL

/**
 * The whole tablet flow against the stand-in TetherGallery on the build machine
 * (10.0.2.2:8000 from the emulator, started with 3 shots on it). Screenshots go to
 * Download/snaptest/ (kept after the test app is removed).
 */
@RunWith(AndroidJUnit4::class)
class TabletFlowTest {
    @get:Rule val rule = createAndroidComposeRule<MainActivity>()

    private val inst = InstrumentationRegistry.getInstrumentation()
    private val app get() = inst.targetContext.applicationContext as SnapApp
    private val dev = "10.0.2.2:8000"
    private var step = 0

    private fun shot(name: String) {
        rule.waitForIdle()
        Thread.sleep(700)
        val bmp = inst.uiAutomation.takeScreenshot() ?: return
        val cr = inst.targetContext.contentResolver
        val v = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, "%02d-%s.png".format(++step, name))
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

    private fun host(path: String): String {
        val c = URL("http://$dev$path").openConnection() as HttpURLConnection
        c.connectTimeout = 5000; c.readTimeout = 10000
        return try { c.inputStream.use { String(it.readBytes()) } } finally { c.disconnect() }
    }

    private fun shoot(name: String, from: String = "sample.jpg") = host("/test/shoot?name=$name&from=$from")

    private fun waitFor(what: String, ms: Long = 30_000, cond: () -> Boolean) {
        try {
            rule.waitUntil(ms) { cond() }
        } catch (e: Throwable) {
            shot("FAILED-$what")
            throw AssertionError("waited ${ms / 1000} s for: $what (wireless: ${app.wireless.state.value.state} — " +
                "${app.wireless.state.value.message})", e)
        }
    }

    private fun tag(t: String): SemanticsNodeInteraction = rule.onNodeWithTag(t, useUnmergedTree = true)

    /** A tap the way the app's own click handling gets it (works for controls scrolled out of view). */
    private fun tap(t: String) {
        tag(t).performSemanticsAction(SemanticsActions.OnClick)
        rule.waitForIdle()
    }

    /** Scroll Settings with a finger until [t] is on screen. */
    private fun swipeTo(t: String) {
        for (i in 0 until 12) {
            val vis = runCatching { tag(t).assertIsDisplayed(); true }.getOrDefault(false)
            if (vis) return
            tag("settingsScroll").performTouchInput { swipeUp(startY = bottom * 0.8f, endY = top + height * 0.35f) }
            rule.waitForIdle()
        }
    }

    private fun shell(cmd: String): String {
        val pfd = inst.uiAutomation.executeShellCommand(cmd)
        return android.os.ParcelFileDescriptor.AutoCloseInputStream(pfd).use { String(it.readBytes()) }
    }

    private fun keyboardUp(): Boolean {
        var up = false
        rule.activityRule.scenario.onActivity {
            up = androidx.core.view.ViewCompat.getRootWindowInsets(it.window.decorView)
                ?.isVisible(androidx.core.view.WindowInsetsCompat.Type.ime()) == true
        }
        return up
    }

    private fun shots() = app.store.current.shots
    private fun current() = shots().firstOrNull { rule.onAllNodes(androidx.compose.ui.test.hasText(it.name)).fetchSemanticsNodes().isNotEmpty() }
    private fun bytesOf(uri: String) = inst.targetContext.contentResolver.openInputStream(Uri.parse(uri))!!.use { it.readBytes() }

    @Test
    fun wholeTabletFlow() {
        // a clean start: default settings, a fresh session, not connected
        app.wireless.disconnect()
        app.settings.resetAll()
        runBlocking { app.store.newSession() }
        rule.waitForIdle()
        shot("start")
        tag("wirelessPane").assertIsDisplayed()

        // connect from the pane: the device already has 3 shots -> offered, not pulled
        tag("paneAddress").performTextInput(dev)
        tap("paneConnect")
        waitFor("connected") { app.wireless.state.value.state == "connected" }
        waitFor("keyboard put away after CONNECT", 8000) { !keyboardUp() }
        waitFor("3 earlier shots offered") { app.wireless.state.value.earlier == 3 }
        assertEquals(0, shots().size)
        assertEquals(listOf(dev), app.settings.now.recent)
        shot("connected-earlier-offered")

        tap("bringIn")
        waitFor("3 shots brought in") { shots().size == 3 }
        waitFor("nothing left to bring in") { app.wireless.state.value.earlier == 0 }
        shot("earlier-brought-in")

        // a new shot on the camera: arrives and is shown
        shoot("DSC_0004.JPG")
        waitFor("new shot arrives") { shots().size == 4 }
        waitFor("new shot shown") { rule.onAllNodes(androidx.compose.ui.test.hasText("DSC_0004.JPG")).fetchSemanticsNodes().isNotEmpty() }
        tag("shotName").assertExists()
        shot("new-shot-shown")

        // stars: 3, same star again clears, then 4 -- in the file too, written in place after the first
        val s4 = shots().last()
        tap("star3")
        waitFor("3 stars") { shots().last().rating == 3 }
        val firstSize = bytesOf(s4.uri).size
        assertEquals(3, Xmp.readRating(bytesOf(s4.uri)))
        tap("star3")
        waitFor("stars cleared") { shots().last().rating == 0 }
        assertEquals(0, Xmp.readRating(bytesOf(s4.uri)))
        tap("star4")
        waitFor("4 stars") { shots().last().rating == 4 }
        val rated = bytesOf(s4.uri)
        assertEquals(4, Xmp.readRating(rated))
        assertEquals("rating changes don't rewrite the file", firstSize, rated.size)
        saveCopy("rated-4-stars.jpg", rated)
        shot("four-stars")

        // filters
        tap("filter4")
        waitFor("filter shows 1") { rule.onAllNodes(androidx.compose.ui.test.hasTestTag("thumb1"), true).fetchSemanticsNodes().isEmpty() }
        tag("thumb0").assertExists()
        shot("filter-4-stars")
        tap("filter0")
        waitFor("all 4 back") { rule.onAllNodes(androidx.compose.ui.test.hasTestTag("thumb3"), true).fetchSemanticsNodes().isNotEmpty() }

        // filmstrip: pick the first
        tap("thumb0")
        waitFor("first shot shown") { rule.onAllNodes(androidx.compose.ui.test.hasText(shots()[0].name)).fetchSemanticsNodes().isNotEmpty() }

        // 100% check where tapped, then back
        tag("viewer").performTouchInput { doubleClick(center) }
        waitFor("100% view") { rule.onAllNodes(androidx.compose.ui.test.hasContentDescription("100%")).fetchSemanticsNodes().isNotEmpty() }
        shot("focus-100-percent")
        tag("focusView").performTouchInput { click(center) }
        waitFor("100% closed") { rule.onAllNodes(androidx.compose.ui.test.hasTestTag("focusView"), true).fetchSemanticsNodes().isEmpty() }

        // a portrait shot (turned by the camera's orientation tag): arrives upright, 100% works
        shoot("DSC_0005.JPG", "portrait.jpg")
        waitFor("portrait arrives") { shots().size == 5 }
        waitFor("portrait shown") { rule.onAllNodes(androidx.compose.ui.test.hasText("DSC_0005.JPG")).fetchSemanticsNodes().isNotEmpty() }
        Thread.sleep(1500)
        shot("portrait-shot")
        tag("viewer").performTouchInput { doubleClick(center) }
        waitFor("portrait 100%") { rule.onAllNodes(androidx.compose.ui.test.hasContentDescription("100%")).fetchSemanticsNodes().isNotEmpty() }
        shot("portrait-100-percent")
        tag("focusView").performTouchInput { click(center) }
        rule.waitForIdle()

        // full screen: bars and pane gone; a tap brings them back
        tap("fullScreen")
        waitFor("bars hidden") { rule.onAllNodes(androidx.compose.ui.test.hasTestTag("settingsBtn"), true).fetchSemanticsNodes().isEmpty() }
        Thread.sleep(800)
        shot("full-screen")
        tag("viewer").performTouchInput { click(center) }
        waitFor("bars back") { rule.onAllNodes(androidx.compose.ui.test.hasTestTag("settingsBtn"), true).fetchSemanticsNodes().isNotEmpty() }

        // tuck the pane away, bring it back
        tap("paneClose")
        waitFor("pane tucked") { rule.onAllNodes(androidx.compose.ui.test.hasTestTag("wirelessPane"), true).fetchSemanticsNodes().isEmpty() }
        assertFalse(app.settings.now.paneOpen)
        shot("pane-tucked")
        tap("paneOpen")
        waitFor("pane back") { rule.onAllNodes(androidx.compose.ui.test.hasTestTag("wirelessPane"), true).fetchSemanticsNodes().isNotEmpty() }

        // Settings: every control
        tap("settingsBtn")
        tag("settingsState").assertExists()
        shot("settings-top")
        swipeTo("prefixField"); tag("prefixField").performTextInput("JOB")
        waitFor("prefix kept") { app.settings.now.prefix == "JOB" }
        rule.onNodeWithText("Next shot: JOB_DSC_0001.JPG", substring = true, useUnmergedTree = true).assertExists()
        swipeTo("patternField"); tag("patternField").performTextClearance(); tag("patternField").performTextInput("{job} {date}")
        swipeTo("jobField"); tag("jobField").performTextInput("Gala")
        waitFor("pattern + job kept") { app.settings.now.pattern == "{job} {date}" && app.settings.now.job == "Gala" }
        rule.onNodeWithText("Next session: Gala 20", substring = true, useUnmergedTree = true).assertExists()
        tap("earlier_all"); assertEquals("all", app.settings.now.earlier)
        tap("earlier_none"); assertEquals("none", app.settings.now.earlier)
        tap("earlier_offer"); assertEquals("offer", app.settings.now.earlier)
        tap("pollPlus"); assertEquals(0.5, app.settings.now.pollSec, 1e-9)
        tap("pollMinus"); assertEquals(0.25, app.settings.now.pollSec, 1e-9)
        tap("retryPlus"); assertEquals(5.0, app.settings.now.retrySec, 1e-9)
        tap("retryMinus"); assertEquals(3.0, app.settings.now.retrySec, 1e-9)
        tap("autoConnectSwitch"); assertFalse(app.settings.now.autoConnect)
        tap("autoConnectSwitch"); assertTrue(app.settings.now.autoConnect)
        tap("autoShowSwitch"); assertFalse(app.settings.now.autoShow)
        tap("autoShowSwitch"); assertTrue(app.settings.now.autoShow)
        tap("keepOnSwitch"); assertFalse(app.settings.now.keepScreenOn)
        tap("keepOnSwitch"); assertTrue(app.settings.now.keepScreenOn)
        tap("paneSwitch"); assertFalse(app.settings.now.paneOpen)
        tap("paneSwitch"); assertTrue(app.settings.now.paneOpen)
        swipeTo("autoShowSwitch")
        shot("settings-saving")
        tap("copyReport")
        rule.waitForIdle()
        rule.onNodeWithText("Copied", useUnmergedTree = true).assertExists()
        // Android 13+ shows its own "Copied" preview, which can take focus so the clipboard
        // can't be read back for a moment: try a few times, then check the same text directly
        var report = ""
        for (i in 0 until 8) {
            inst.runOnMainSync {
                report = runCatching {
                    inst.targetContext.getSystemService(ClipboardManager::class.java).primaryClip?.getItemAt(0)?.text?.toString()
                }.getOrNull() ?: ""
            }
            if (report.isNotEmpty()) break
            Thread.sleep(500)
        }
        if (report.isEmpty() && android.os.Build.VERSION.SDK_INT >= 33) {
            report = reportText(inst.targetContext, app)
        }
        assertTrue("report copied: $report", report.startsWith("SNAP FOR ANDROID REPORT"))
        assertFalse("no file names in the report: $report", report.contains("DSC_"))
        assertFalse("no folder names in the report", report.contains(app.store.current.folder))
        saveCopy("report.txt", report.toByteArray())
        swipeTo("copyReport")
        shot("settings-messages")
        tap("settingsBack")

        // the prefix is used for the next shot
        shoot("DSC_0006.JPG")
        waitFor("prefixed shot") { shots().any { it.name == "JOB_DSC_0006.JPG" } }

        // NEW SESSION: confirm, the device is cleared, the new folder uses the pattern
        val oldFolder = app.store.current.folder
        tap("newSession")
        tag("confirmNew").assertExists()
        shot("new-session-confirm")
        tap("confirmNew")
        waitFor("new session") { app.store.current.folder != oldFolder && shots().isEmpty() }
        assertTrue(app.store.current.folder, app.store.current.folder.startsWith("Gala 20"))
        waitFor("device cleared") { host("/cgi-bin/get_images.py").isBlank() }
        waitFor("on device 0") { app.wireless.state.value.onDevice == 0 }
        // the camera's numbering may start over: DSC_0001 comes in again, into the new session
        shoot("DSC_0001.JPG")
        waitFor("first shot of the new session") { shots().any { it.name == "JOB_DSC_0001.JPG" } }
        shot("new-session-first-shot")

        // disconnect, then reconnect from Settings' recent devices
        tap("paneDisconnect")
        waitFor("disconnected") { app.wireless.state.value.state == "off" }
        shot("disconnected")
        tap("paneSettings")
        tap("recent_$dev")
        waitFor("reconnected") { app.wireless.state.value.state == "connected" }

        // reset all settings
        tap("resetAll")
        tap("confirmReset")
        waitFor("settings reset") { app.settings.now.prefix.isEmpty() && app.settings.now.recent.isEmpty() && app.settings.now.pattern.startsWith("Snap Session") }
        tap("settingsBack")

        // the camera name goes with the connection
        tap("paneDisconnect")
        waitFor("disconnected again") { app.wireless.state.value.state == "off" }
        tag("topState").assertTextEquals("Not connected")              // no camera name left behind
        assertTrue(rule.onAllNodes(androidx.compose.ui.test.hasText("D810", substring = true), true).fetchSemanticsNodes().isEmpty())
        // settings were reset, so the address is gone: CONNECT with an empty box says so, then type it
        tap("paneConnect")
        waitFor("asks for the address") { app.wireless.state.value.message.startsWith("Type the device's address") }
        shot("empty-address")
        tag("paneAddress").performTextInput(dev)
        tap("paneConnect")
        waitFor("connected once more") { app.wireless.state.value.state == "connected" }
        waitFor("keyboard put away again", 8000) { !keyboardUp() }

        // the tablet held upright: the same screen, turned (1200 x 2000)
        val wm = inst.uiAutomation
        val size = shell("wm size").substringAfterLast(":").trim()
        val (w, h) = size.split("x").map { it.trim().toInt() }
        shell("wm size ${minOf(w, h)}x${maxOf(w, h)}")
        Thread.sleep(3000)
        shot("tablet-portrait")
        tag("wirelessPane").assertExists()
        tag("star4").assertExists()
        shell("wm size ${maxOf(w, h)}x${minOf(w, h)}")
        Thread.sleep(3000)
        shot("tablet-landscape-end")

        // memory after the whole flow (the tablet has 4 GB in all)
        System.gc(); Thread.sleep(1500)
        val am = inst.targetContext.getSystemService(android.app.ActivityManager::class.java)
        val mi = am.getProcessMemoryInfo(intArrayOf(android.os.Process.myPid()))[0]
        val mb = mi.totalPss / 1024
        saveCopy("memory.txt", "Snap's memory after the whole flow: $mb MB (Java ${mi.dalvikPss / 1024}, native ${mi.nativePss / 1024}, other ${mi.otherPss / 1024})\n".toByteArray())
        assertTrue("memory $mb MB", mb < 450)
    }
}
