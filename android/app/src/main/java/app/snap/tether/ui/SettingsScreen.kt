package app.snap.tether.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.Remove
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.snap.tether.BuildConfigInfo
import app.snap.tether.SnapApp
import app.snap.tether.store.Names
import app.snap.tether.store.Settings
import app.snap.tether.camera.Tether
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SettingsScreen(app: SnapApp, onBack: () -> Unit) {
    BackHandler(onBack = onBack)
    val s by app.settings.flow.collectAsState()
    val st by app.wireless.state.collectAsState()
    val session by app.store.session.collectAsState()
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var address by remember { mutableStateOf(if (s.host.isEmpty()) "" else "${s.host}:${s.port}") }
    var copied by remember { mutableStateOf(false) }
    var confirmReset by remember { mutableStateOf(false) }
    val hideKeyboard = rememberHideKeyboard()
    fun go(to: String) { hideKeyboard(); app.wireless.connect(to) }

    Column(Modifier.fillMaxSize().background(C.bg).windowInsetsPadding(WindowInsets.safeDrawing)) {
        Row(Modifier.fillMaxWidth().height(64.dp).background(C.panel).padding(horizontal = 8.dp),
            verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = onBack, modifier = Modifier.size(TOUCH).testTag("settingsBack")) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back", tint = C.text, modifier = Modifier.size(30.dp))
            }
            Spacer(Modifier.width(8.dp))
            Text("Settings", color = C.text, fontSize = 22.sp, fontWeight = FontWeight.SemiBold)
        }
        Box(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).testTag("settingsScroll"),
            contentAlignment = Alignment.TopCenter) {
            Column(Modifier.widthIn(max = 780.dp).fillMaxWidth().padding(horizontal = 24.dp, vertical = 8.dp)) {

                SectionTitle("Camera on a cable")
                Card {
                    val cam by app.tether.state.collectAsState()
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Dot(camColor(cam))
                        Spacer(Modifier.width(10.dp))
                        Text(camWord(cam) + (if (cam.model.isNotEmpty() && cam.phase != Tether.Phase.NONE) " — ${cam.model}" else ""),
                            color = C.text, fontSize = 15.sp, modifier = Modifier.weight(1f).testTag("camSettingsState"))
                        if (!cam.connected) BigButton("Connect", primary = true, onClick = { app.tether.connectNow() })
                    }
                    SwitchRow("Connect to a camera as soon as it's plugged in", s.cameraAutoConnect, "camAutoSwitch") { on ->
                        app.settings.update { it.copy(cameraAutoConnect = on) }
                    }
                    Text("SAVE TO (also on the Camera pane)", color = C.text, fontSize = 16.sp,
                        modifier = Modifier.padding(top = 14.dp, bottom = 8.dp))
                    Choice(listOf("card" to "Card\n(RAWs stay there)", "both" to "Card and\ntablet", "tablet" to "Tablet only\n(no card needed)"),
                        s.saveTo, "saveToSetting") { k -> app.tether.send(Tether.Cmd.SaveTo(k)) }
                    SwitchRow("Review each shot on the camera's screen", s.lcdReview, "reviewSwitch",
                        help = if (cam.reviewSupported == false) "This camera doesn't let a computer change this; RAW copies still wait while you review." else null) { on ->
                        app.settings.update { it.copy(lcdReview = on) }; app.tether.send(Tether.Cmd.Review)
                    }
                    if (s.lcdReview) Stepper("RAW copies wait after the last shot", s.lcdHoldSec, "s", listOf(3.0, 5.0, 8.0, 12.0, 20.0), "hold") { v ->
                        app.settings.update { it.copy(lcdHoldSec = v) }
                    }
                    SwitchRow("The tablet's volume buttons fire the shutter", s.volumeShutter, "volumeSwitch") { on ->
                        app.settings.update { it.copy(volumeShutter = on) }
                    }
                    TextRow("Name for shots straight to the tablet", s.memoryPrefix, "SNAP", "memoryPrefixField",
                        help = "Used when the camera gives no file name: ${s.memoryPrefix.ifEmpty { "SNAP" }}_0001.JPG") { v ->
                        app.settings.update { it.copy(memoryPrefix = Names.clean(v).take(12)) }
                    }
                    Text("Main settings on the Camera pane", color = C.text, fontSize = 16.sp, modifier = Modifier.padding(top = 14.dp, bottom = 8.dp))
                    val known = (cam.all ?: cam.quick).ifEmpty { null }
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        val opts = known?.filter { it.writable && !app.tether.managed(it) }?.map { it.def.name to it.def.label }
                            ?: QUICK_LABELS.toList()
                        for ((name, label) in opts) {
                            val on = name in s.quick
                            Box(
                                Modifier.height(48.dp).background(if (on) C.accent else C.raised, RoundedCornerShape(10.dp))
                                    .clickable {
                                        app.settings.update { it.copy(quick = if (on) it.quick - name else it.quick + name) }
                                        app.tether.send(Tether.Cmd.Refresh)
                                    }.padding(horizontal = 14.dp).testTag("quick_$name"),
                                contentAlignment = Alignment.Center,
                            ) { Text(label, color = if (on) androidx.compose.ui.graphics.Color.White else C.text, fontSize = 15.sp) }
                        }
                    }
                    if (known == null) Text("Connect the camera to choose from all of its settings.", color = C.dim, fontSize = 13.sp,
                        modifier = Modifier.padding(top = 6.dp))
                    BigButton("Main settings back to the usual ones", onClick = {
                        app.settings.update { it.copy(quick = Settings.DEFAULT_QUICK) }; app.tether.send(Tether.Cmd.Refresh)
                    }, modifier = Modifier.padding(top = 10.dp).testTag("quickReset"))
                    Text("RAW files go into the session folder next to their JPEGs. Stars are written into the RAW too " +
                        "(where Photo Mechanic looks first).", color = C.dim, fontSize = 13.sp, modifier = Modifier.padding(top = 10.dp))
                }

                SectionTitle("Wireless device")
                Card {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(
                            value = address, onValueChange = { address = it }, singleLine = true,
                            label = { Text("Address") }, placeholder = { Text("192.168.8.1:8000") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                            keyboardActions = KeyboardActions(onGo = { go(address) }),
                            textStyle = TextStyle(fontSize = 18.sp, color = C.text),
                            modifier = Modifier.weight(1f).testTag("addressField"),
                        )
                        Spacer(Modifier.width(12.dp))
                        if (st.state == "connected" || st.state == "connecting" || st.state == "waiting") {
                            BigButton("Disconnect", onClick = { app.wireless.disconnect() }, modifier = Modifier.testTag("disconnectBtn"))
                        } else {
                            BigButton("Connect", primary = true, onClick = { go(address) },
                                modifier = Modifier.testTag("connectBtn"))
                        }
                    }
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 10.dp)) {
                        Dot(C.forState(st.state))
                        Spacer(Modifier.width(10.dp))
                        Text(stateWord(st) + " — " + st.message, color = C.text, fontSize = 15.sp,
                            modifier = Modifier.testTag("settingsState"))
                    }
                    if (s.recent.isNotEmpty()) {
                        Text("Recent devices", color = C.dim, fontSize = 14.sp, modifier = Modifier.padding(top = 14.dp, bottom = 6.dp))
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            s.recent.forEach { r ->
                                BigButton(r, onClick = { address = r; go(r) }, modifier = Modifier.testTag("recent_$r"))
                            }
                            BigButton("Forget these", onClick = { app.settings.update { it.copy(recent = emptyList()) } },
                                modifier = Modifier.testTag("forgetRecent"))
                        }
                    }
                    SwitchRow("Connect to the last device when Snap opens", s.autoConnect, "autoConnectSwitch") { on ->
                        app.settings.update { it.copy(autoConnect = on) }
                    }
                    Text("Shots already on the device when Snap connects", color = C.text, fontSize = 16.sp,
                        modifier = Modifier.padding(top = 14.dp, bottom = 8.dp))
                    Choice(listOf("offer" to "Offer them\n(BRING IN button)", "all" to "Bring them\nall in",
                        "none" to "Leave them\non the device"), s.earlier, "earlier") { k ->
                        app.settings.update { it.copy(earlier = k) }
                    }
                }

                SectionTitle("Timing")
                Card {
                    Stepper("Check for new shots every", s.pollSec, "s", listOf(0.1, 0.25, 0.5, 1.0, 2.0, 5.0), "poll") { v ->
                        app.settings.update { it.copy(pollSec = v) }
                    }
                    Spacer(Modifier.height(10.dp))
                    Stepper("Device gone: try again every", s.retrySec, "s", listOf(1.0, 2.0, 3.0, 5.0, 10.0, 15.0), "retry") { v ->
                        app.settings.update { it.copy(retrySec = v) }
                    }
                }

                SectionTitle("Saving")
                Card {
                    Text("Shots go into Pictures › Snap › (session folder) on this tablet, where Gallery, Files and a " +
                        "computer connected by USB can find them. Stars are written into each JPEG (XMP), which " +
                        "Photo Mechanic, Lightroom and Bridge read.", color = C.dim, fontSize = 14.sp)
                    Text("This session: ${session.folder}", color = C.text, fontSize = 15.sp,
                        modifier = Modifier.padding(top = 10.dp).testTag("thisSession"))
                    TextRow("Session folder name", s.pattern, "Snap Session {date} {time}", "patternField",
                        help = "{date} {time} {job} are filled in. Next session: ${Names.sessionName(s.pattern, s.job)}") { v ->
                        app.settings.update { it.copy(pattern = v) }
                    }
                    TextRow("Job name ({job})", s.job, "(none)", "jobField") { v -> app.settings.update { it.copy(job = v) } }
                    TextRow("Put before every file name", s.prefix, "(nothing)", "prefixField",
                        help = "Next shot: " + Names.withPrefix(s.prefix, "DSC_0001.JPG")) { v ->
                        app.settings.update { it.copy(prefix = v) }
                    }
                }

                SectionTitle("Viewing")
                Card {
                    SwitchRow("Show each new shot as it arrives", s.autoShow, "autoShowSwitch") { on ->
                        app.settings.update { it.copy(autoShow = on) }
                    }
                    SwitchRow("Keep the screen on while Snap is open", s.keepScreenOn, "keepOnSwitch") { on ->
                        app.settings.update { it.copy(keepScreenOn = on) }
                    }
                    SwitchRow("Show the Wireless pane", s.paneOpen, "paneSwitch") { on ->
                        app.settings.update { it.copy(paneOpen = on) }
                    }
                }

                SectionTitle("Status and device messages")
                Card {
                    val heard = if (st.lastHeard > 0) SimpleDateFormat("HH:mm:ss", Locale.US).format(Date(st.lastHeard)) else "—"
                    Text(
                        "State: ${stateWord(st)}\nDevice: ${st.kind.ifEmpty { "—" }}  ${if (st.host.isNotEmpty()) "${st.host}:${st.port}" else ""}\n" +
                            "Camera: ${st.camera ?: "—"}\nReceived ${st.received} · couldn't be fetched ${st.failed} · " +
                            "on the device ${st.onDevice} · not brought in ${st.earlier}\nLast heard from the device: $heard",
                        color = C.text, fontSize = 15.sp, fontFamily = FontFamily.Monospace,
                    )
                    Box(Modifier.fillMaxWidth().padding(top = 12.dp).heightIn(min = 120.dp, max = 260.dp)
                        .background(C.bg, RoundedCornerShape(8.dp)).padding(10.dp)) {
                        val lines = st.log.reversed()
                        Text(if (lines.isEmpty()) "No messages yet." else lines.joinToString("\n"), color = C.text,
                            fontSize = 13.sp, fontFamily = FontFamily.Monospace,
                            modifier = Modifier.verticalScroll(rememberScrollState()).testTag("deviceMessages"))
                    }
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 12.dp)) {
                        BigButton(if (copied) "Copied" else "Copy Report", icon = Icons.Filled.ContentCopy,
                            modifier = Modifier.testTag("copyReport"), onClick = {
                                copyReport(ctx, app)
                                copied = true
                                scope.launch { delay(2000); copied = false }
                            })
                        Spacer(Modifier.width(12.dp))
                        Text("Plain text, with file and folder names replaced by [file name] / [folder name].",
                            color = C.dim, fontSize = 13.sp, modifier = Modifier.weight(1f))
                    }
                }

                SectionTitle("About")
                Card {
                    Text("Snap for Android ${BuildConfigInfo.version(ctx)} · Android ${Build.VERSION.RELEASE}", color = C.text, fontSize = 15.sp)
                    BigButton("Reset all settings", onClick = { confirmReset = true },
                        modifier = Modifier.padding(top = 12.dp).testTag("resetAll"))
                }
                Spacer(Modifier.height(40.dp))
            }
        }
    }
    if (confirmReset) {
        AlertDialog(
            onDismissRequest = { confirmReset = false },
            title = { Text("Reset all settings?", fontSize = 22.sp) },
            text = { Text("The device address, recent devices and every choice here go back to how Snap started. " +
                "Shots and sessions aren't touched.", fontSize = 17.sp) },
            confirmButton = { BigButton("Reset", danger = true, modifier = Modifier.testTag("confirmReset"), onClick = {
                confirmReset = false; app.settings.resetAll(); address = ""
            }) },
            dismissButton = { BigButton("Cancel", onClick = { confirmReset = false }) },
            containerColor = C.panel,
        )
    }
}

private val QUICK_LABELS = linkedMapOf("iso" to "ISO Speed", "f-number" to "F-Number", "shutterspeed" to "Shutter Speed",
    "exposurecompensation" to "Exposure Compensation", "whitebalance" to "WhiteBalance", "d01e" to "Color Temperature (K)",
    "imagequality" to "Image Quality", "exposuremetermode" to "Exposure Metering Mode", "focusmode" to "Focus Mode",
    "autoiso" to "Auto ISO", "focusmetermode" to "Focus Metering Mode", "capturemode" to "Still Capture Mode", "dlighting" to "Active D-Lighting")

fun reportText(ctx: Context, app: SnapApp): String {
    val st = app.wireless.state.value
    val lines = ArrayList<String>()
    lines += "SNAP FOR ANDROID REPORT " + SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())
    lines += "Snap ${BuildConfigInfo.version(ctx)} on Android ${Build.VERSION.RELEASE} (${Build.MANUFACTURER} ${Build.MODEL})"
    lines += "Wireless: ${st.state}, ${st.kind.ifEmpty { "-" }}, camera ${st.camera ?: "-"}"
    lines += "Received ${st.received}, failed ${st.failed}, on device ${st.onDevice}, not brought in ${st.earlier}, downloading ${st.downloading}"
    lines += "Message: ${st.message}"
    lines += "Shots in this session: ${app.store.current.shots.size}"
    val cam = app.tether.state.value
    lines += "Camera (cable): ${cam.phase}, ${cam.model.ifEmpty { "-" }}, battery ${cam.battery ?: "-"}%, ${cam.freeText.ifEmpty { "-" }}, " +
        "SAVE TO ${cam.saveTo}, RAWs queued ${cam.rawQueue}, rated RAWs on card ${cam.ratedOnCard}"
    lines += "--- device messages ---"
    lines += app.wireless.reportLines()
    lines += "--- camera messages ---"
    lines += app.tether.logText().lines()
    val folders = app.store.pastFolders() + app.store.current.folder
    return Names.scrub(lines.joinToString("\n"), folders)
}

private fun copyReport(ctx: Context, app: SnapApp) {
    val cm = ctx.getSystemService(ClipboardManager::class.java)
    cm.setPrimaryClip(ClipData.newPlainText("Snap report", reportText(ctx, app)))
}

@Composable
private fun Card(content: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().background(C.panel, RoundedCornerShape(12.dp))
        .border(1.dp, C.border, RoundedCornerShape(12.dp)).padding(18.dp)) { content() }
}

@Composable
private fun SwitchRow(label: String, on: Boolean, tag: String, help: String? = null, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = TOUCH).clickable { onChange(!on) }.testTag(tag),
        verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(label, color = C.text, fontSize = 16.sp)
            if (help != null) Text(help, color = C.dim, fontSize = 13.sp)
        }
        Switch(checked = on, onCheckedChange = onChange,
            colors = SwitchDefaults.colors(checkedTrackColor = C.accent, checkedThumbColor = Color.White))
    }
}

@Composable
private fun Choice(options: List<Pair<String, String>>, selected: String, tag: String, onPick: (String) -> Unit) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        options.forEach { (k, label) ->
            val on = k == selected
            Box(Modifier.weight(1f).heightIn(min = 72.dp)
                .background(if (on) C.accent else C.raised, RoundedCornerShape(10.dp))
                .border(1.dp, if (on) C.accent else C.border, RoundedCornerShape(10.dp))
                .clickable { onPick(k) }.padding(8.dp).testTag("${tag}_$k"),
                contentAlignment = Alignment.Center) {
                Text(label, color = if (on) Color.White else C.text, fontSize = 15.sp,
                    fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
                    textAlign = androidx.compose.ui.text.style.TextAlign.Center)
            }
        }
    }
}

@Composable
private fun Stepper(label: String, value: Double, unit: String, steps: List<Double>, tag: String, onChange: (Double) -> Unit) {
    val i = steps.indexOfFirst { it >= value - 1e-9 }.let { if (it < 0) steps.size - 1 else it }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(label, color = C.text, fontSize = 16.sp, modifier = Modifier.weight(1f))
        BigButton("", icon = Icons.Filled.Remove, enabled = i > 0, onClick = { onChange(steps[maxOf(0, i - 1)]) },
            modifier = Modifier.width(72.dp).testTag("${tag}Minus"))
        Text(fmt(value) + " " + unit, color = C.text, fontSize = 18.sp, fontWeight = FontWeight.SemiBold,
            textAlign = androidx.compose.ui.text.style.TextAlign.Center,
            modifier = Modifier.width(96.dp).testTag("${tag}Value"))
        BigButton("", icon = Icons.Filled.Add, enabled = i < steps.size - 1, onClick = { onChange(steps[minOf(steps.size - 1, i + 1)]) },
            modifier = Modifier.width(72.dp).testTag("${tag}Plus"))
    }
}

private fun fmt(v: Double) = if (v == Math.floor(v)) v.toInt().toString() else v.toString()

@Composable
private fun TextRow(label: String, value: String, placeholder: String, tag: String, help: String? = null, onChange: (String) -> Unit) {
    val hideKeyboard = rememberHideKeyboard()
    Column(Modifier.padding(top = 14.dp)) {
        OutlinedTextField(
            value = value, onValueChange = onChange, singleLine = true,
            label = { Text(label) }, placeholder = { Text(placeholder) },
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { hideKeyboard() }),
            textStyle = TextStyle(fontSize = 18.sp, color = C.text),
            modifier = Modifier.fillMaxWidth().testTag(tag),
        )
        if (help != null) Text(help, color = C.dim, fontSize = 14.sp, modifier = Modifier.padding(top = 4.dp, start = 4.dp))
    }
}
