package app.snap.tether.ui

import app.snap.tether.camera.Ptp
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.CenterFocusStrong
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.snap.tether.SnapApp
import app.snap.tether.camera.NikonSettings
import app.snap.tether.camera.Tether

fun camWord(s: Tether.State) = when (s.phase) {
    Tether.Phase.CONNECTED -> "Connected"
    Tether.Phase.CONNECTING -> "Connecting…"
    Tether.Phase.ASKING -> "Waiting for permission…"
    Tether.Phase.FOUND -> "Camera found"
    Tether.Phase.LOST -> "Camera lost"
    Tether.Phase.NONE -> "No camera"
}

fun camColor(s: Tether.State) = when (s.phase) {
    Tether.Phase.CONNECTED -> C.ready
    Tether.Phase.CONNECTING, Tether.Phase.ASKING, Tether.Phase.FOUND -> C.warn
    Tether.Phase.LOST -> C.error
    Tether.Phase.NONE -> C.dim
}

/** The camera side of the pane: shoot, SAVE TO, the main settings, RAWs, status. */
@Composable
fun CameraPaneBody(app: SnapApp, onAllSettings: () -> Unit, onPick: (NikonSettings.View) -> Unit, onBracket: () -> Unit) {
    val st by app.tether.state.collectAsState()
    Row(verticalAlignment = Alignment.CenterVertically) {
        Dot(camColor(st), 16)
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text(camWord(st), color = C.text, fontSize = 21.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.testTag("camState"))
            if (st.model.isNotEmpty() && st.phase != Tether.Phase.NONE) Text(st.model, color = C.text, fontSize = 15.sp)
        }
    }
    if (!st.connected) {
        Text(st.detail.ifEmpty { "Plug the camera into the tablet's USB-C port with a cable and turn it on." },
            color = C.dim, fontSize = 14.sp)
        BigButton("CONNECT CAMERA", primary = true, onClick = { app.tether.connectNow() },
            enabled = st.phase != Tether.Phase.CONNECTING && st.phase != Tether.Phase.ASKING,
            modifier = Modifier.fillMaxWidth().testTag("camConnect"))
        return
    }
    // status line
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Box(Modifier.weight(1f).background(C.raised, RoundedCornerShape(10.dp)).padding(10.dp)) {
            Column {
                Text(st.battery?.let { "$it%" } ?: "—", color = if ((st.battery ?: 100) <= 20) C.warn else C.text,
                    fontSize = 22.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.testTag("camBattery"))
                Text("Battery", color = C.dim, fontSize = 13.sp)
            }
        }
        Box(Modifier.weight(1f).background(C.raised, RoundedCornerShape(10.dp)).padding(10.dp)) {
            Column {
                Text(st.shotsLeft?.toString() ?: if (st.noCard) "No card" else "—",
                    color = if (st.noCard && st.saveTo != "tablet") C.warn else C.text, fontSize = 22.sp,
                    fontWeight = FontWeight.SemiBold, maxLines = 1, modifier = Modifier.testTag("camShotsLeft"))
                Text(if (st.noCard) "Memory card" else "Shots left · ${st.freeText}", color = C.dim, fontSize = 13.sp, maxLines = 1,
                    overflow = TextOverflow.Ellipsis)
            }
        }
    }
    // shutter + AF
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(
            Modifier.weight(1f).height(88.dp)
                .background(if (st.shooting) C.accent.copy(alpha = 0.6f) else C.accent, RoundedCornerShape(16.dp))
                .clickable { app.tether.send(Tether.Cmd.Shoot) }.testTag("shoot"),
            contentAlignment = Alignment.Center,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(30.dp).border(4.dp, Color.White, CircleShape))
                Spacer(Modifier.width(12.dp))
                Text("SHOOT", color = Color.White, fontSize = 24.sp, fontWeight = FontWeight.Bold)
            }
        }
        Box(
            Modifier.size(88.dp).background(C.raised, RoundedCornerShape(16.dp)).border(1.dp, C.border, RoundedCornerShape(16.dp))
                .clickable { app.tether.send(Tether.Cmd.Autofocus) }.testTag("af"),
            contentAlignment = Alignment.Center,
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Icon(Icons.Filled.CenterFocusStrong, null, tint = C.text, modifier = Modifier.size(30.dp))
                Text("AF", color = C.text, fontSize = 15.sp, fontWeight = FontWeight.Bold)
            }
        }
    }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        BigButton(when (st.live) { "on" -> "LIVE VIEW ON"; "starting" -> "STARTING…"; else -> "LIVE VIEW" },
            primary = st.live == "on", onClick = { app.tether.send(Tether.Cmd.Live(st.live == "off")) },
            modifier = Modifier.weight(1f).testTag("liveView"))
        BigButton(st.bracket.ifEmpty { "BRACKET…" }, onClick = onBracket, enabled = st.bracket.isEmpty(),
            modifier = Modifier.weight(1f).testTag("bracket"))
    }
    // SAVE TO
    Text("SAVE TO", color = C.dim, fontSize = 13.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.sp)
    Row(Modifier.fillMaxWidth().background(C.raised, RoundedCornerShape(10.dp)).padding(4.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        for ((k, label) in listOf("card" to "CARD", "both" to "BOTH", "tablet" to "TABLET")) {
            val on = st.saveTo == k
            Box(
                Modifier.weight(1f).height(52.dp).background(if (on) C.accent else Color.Transparent, RoundedCornerShape(8.dp))
                    .clickable { app.tether.send(Tether.Cmd.SaveTo(k)) }.testTag("saveTo_$k"),
                contentAlignment = Alignment.Center,
            ) { Text(label, color = if (on) Color.White else C.text, fontSize = 16.sp, fontWeight = FontWeight.Bold) }
        }
    }
    Text(when (st.saveTo) {
        "card" -> "JPEGs come to the tablet; RAWs stay on the card."
        "both" -> "Everything is saved on the card and copied to the tablet (RAWs once you pause)."
        else -> "Straight to the tablet from the camera's memory; nothing on the card."
    }, color = C.dim, fontSize = 13.sp)
    if (st.saveToNote.isNotEmpty()) Text(st.saveToNote, color = C.warn, fontSize = 13.sp)
    // RAWs
    if (st.copying.isNotEmpty() || st.rawQueue > 0) {
        Column(Modifier.fillMaxWidth().background(C.raised, RoundedCornerShape(10.dp)).padding(10.dp)) {
            Text(if (st.copying.isNotEmpty()) "Copying a RAW…" else "${st.rawQueue} RAW${if (st.rawQueue == 1) "" else "s"} to copy when you pause" +
                if (st.live == "on") " (after live view)" else "",
                color = C.text, fontSize = 15.sp, modifier = Modifier.testTag("rawQueue"))
            if (st.copying.isNotEmpty()) {
                Spacer(Modifier.height(6.dp))
                LinearProgressIndicator(progress = { st.copyDone }, modifier = Modifier.fillMaxWidth(), color = C.accent)
                if (st.rawQueue > 1) Text("${st.rawQueue - 1} more after this one", color = C.dim, fontSize = 13.sp)
            }
        }
    }
    val session by app.store.session.collectAsState()
    val rated = session.shots.count { it.rating > 0 && it.rawUri == null && it.card != null }
    BigButton(if (rated > 0) "COPY RATED RAWS ($rated)" else "COPY RATED RAWS",
        onClick = { app.tether.send(Tether.Cmd.CopyRated) }, primary = rated > 0,
        modifier = Modifier.fillMaxWidth().testTag("copyRated"))
    // main settings
    Text("CAMERA SETTINGS", color = C.dim, fontSize = 13.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.sp,
        modifier = Modifier.padding(top = 6.dp))
    if (st.quick.isEmpty()) Text("Reading the camera's settings…", color = C.dim, fontSize = 14.sp)
    for (v in st.quick) SettingTile(app, v, onPick)
    BigButton("All camera settings…", icon = Icons.Filled.Tune, onClick = onAllSettings,
        modifier = Modifier.fillMaxWidth().testTag("allSettings"))
    BigButton("Disconnect camera", onClick = { app.tether.send(Tether.Cmd.Disconnect) },
        modifier = Modifier.fillMaxWidth().testTag("camDisconnect"))
}

/** One setting: its value big, ◀ ▶ to step through the choices, tap for all of them. */
@Composable
fun SettingTile(app: SnapApp, v: NikonSettings.View, onPick: (NikonSettings.View) -> Unit, wide: Boolean = false) {
    val locked = !v.writable || app.tether.managed(v)
    val idx = v.indexOfCurrent()
    val canStep = !locked && v.choices.size > 1 && idx >= 0
    Row(
        Modifier.fillMaxWidth().heightIn(min = 64.dp).background(C.raised, RoundedCornerShape(10.dp))
            .border(1.dp, C.border, RoundedCornerShape(10.dp)).testTag("setting_${v.def.name}"),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (canStep) StepArrow(Icons.Filled.ChevronLeft, idx > 0, "prev_${v.def.name}") {
            app.tether.send(Tether.Cmd.Set(v.def.code, v.choices[idx - 1].value))
        }
        Column(
            Modifier.weight(1f).clickable(enabled = !locked) { onPick(v) }.padding(horizontal = 10.dp, vertical = 8.dp)
                .testTag("open_${v.def.name}"),
            horizontalAlignment = if (canStep) Alignment.CenterHorizontally else Alignment.Start,
        ) {
            Text(v.def.label, color = C.dim, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (locked) { Icon(Icons.Filled.Lock, null, tint = C.dim, modifier = Modifier.size(16.dp)); Spacer(Modifier.width(4.dp)) }
                Text(v.current.ifEmpty { "—" }, color = if (locked) C.dim else C.text, fontSize = if (wide) 18.sp else 20.sp,
                    fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis,
                    textAlign = if (canStep) TextAlign.Center else TextAlign.Start,
                    modifier = Modifier.testTag("value_${v.def.name}"))
            }
        }
        if (canStep) StepArrow(Icons.Filled.ChevronRight, idx < v.choices.size - 1, "next_${v.def.name}") {
            app.tether.send(Tether.Cmd.Set(v.def.code, v.choices[idx + 1].value))
        }
    }
}

@Composable
private fun StepArrow(icon: androidx.compose.ui.graphics.vector.ImageVector, enabled: Boolean, tag: String, onClick: () -> Unit) {
    Box(
        Modifier.size(width = 52.dp, height = 64.dp).clickable(enabled = enabled, onClick = onClick).testTag(tag),
        contentAlignment = Alignment.Center,
    ) { Icon(icon, null, tint = if (enabled) C.text else C.border, modifier = Modifier.size(32.dp)) }
}

/** Every choice of a setting as a big button; numbers get − / + and a box to type in. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SettingPicker(app: SnapApp, v: NikonSettings.View, onDone: () -> Unit) {
    val hide = rememberHideKeyboard()
    fun set(x: Any) { hide(); app.tether.send(Tether.Cmd.Set(v.def.code, x)); onDone() }
    AlertDialog(
        onDismissRequest = onDone,
        containerColor = C.panel,
        title = { Text(v.def.label, fontSize = 22.sp, color = C.text) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()).testTag("picker"), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("Now: ${v.current}", color = C.dim, fontSize = 15.sp)
                when {
                    v.choices.isNotEmpty() -> FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        v.choices.forEachIndexed { i, ch ->
                            val on = ch.label == v.current
                            Box(
                                Modifier.widthIn(min = 96.dp).height(56.dp)
                                    .background(if (on) C.accent else C.raised, RoundedCornerShape(10.dp))
                                    .border(1.dp, C.border, RoundedCornerShape(10.dp))
                                    .clickable { set(ch.value) }.padding(horizontal = 14.dp).testTag("choice_$i"),
                                contentAlignment = Alignment.Center,
                            ) { Text(ch.label, color = if (on) Color.White else C.text, fontSize = 17.sp, fontWeight = FontWeight.SemiBold) }
                        }
                    }
                    v.range != null -> {
                        val cur = (v.desc.current as? Number)?.toLong() ?: 0L
                        var text by remember { mutableStateOf(cur.toString()) }
                        val step = v.step.toLong().coerceAtLeast(1)
                        val r = v.range
                        fun clamp(x: Long) = x.coerceIn(r.start.toLong(), r.endInclusive.toLong()).let { it - (it - r.start.toLong()) % step }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            for (d in listOf(-10 * step, -step, step, 10 * step)) {
                                BigButton((if (d > 0) "+" else "−") + kotlin.math.abs(d), onClick = { set(clamp(cur + d)) },
                                    modifier = Modifier.weight(1f).testTag("step_$d"))
                            }
                        }
                        OutlinedTextField(text, { text = it.filter { c -> c.isDigit() || c == '-' } }, singleLine = true,
                            label = { Text("${r.start.toLong()} – ${r.endInclusive.toLong()}") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number, imeAction = ImeAction.Done),
                            keyboardActions = KeyboardActions(onDone = { text.toLongOrNull()?.let { set(clamp(it)) } }),
                            textStyle = androidx.compose.ui.text.TextStyle(fontSize = 20.sp, color = C.text),
                            modifier = Modifier.fillMaxWidth().testTag("rangeText"))
                        BigButton("SET", primary = true, onClick = { text.toLongOrNull()?.let { set(clamp(it)) } },
                            modifier = Modifier.fillMaxWidth().testTag("rangeSet"))
                    }
                    v.desc.type == Ptp.DTC_STR -> {
                        var text by remember { mutableStateOf(v.current) }
                        OutlinedTextField(text, { text = it.take(64) }, singleLine = true,
                            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                            keyboardActions = KeyboardActions(onDone = { set(text) }),
                            textStyle = androidx.compose.ui.text.TextStyle(fontSize = 20.sp, color = C.text),
                            modifier = Modifier.fillMaxWidth().testTag("textValue"))
                        BigButton("SET", primary = true, onClick = { set(text) }, modifier = Modifier.fillMaxWidth().testTag("textSet"))
                    }
                    else -> Text("This one can only be read.", color = C.dim, fontSize = 15.sp)
                }
            }
        },
        confirmButton = { BigButton("Close", onClick = onDone, modifier = Modifier.testTag("pickerClose")) },
    )
}

/** Every setting the camera has, by section, big rows; a box to find one by name. */
@Composable
fun AllSettingsScreen(app: SnapApp, onBack: () -> Unit) {
    val st by app.tether.state.collectAsState()
    var find by remember { mutableStateOf("") }
    var picking by remember { mutableStateOf<NikonSettings.View?>(null) }
    BackHandler(onBack = onBack)
    androidx.compose.runtime.LaunchedEffect(Unit) { app.tether.send(Tether.Cmd.ReadAll) }
    Column(Modifier.fillMaxSize().background(C.bg).windowInsetsPadding(WindowInsets.safeDrawing)) {
        Row(Modifier.fillMaxWidth().height(64.dp).background(C.panel).padding(horizontal = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = onBack, modifier = Modifier.size(TOUCH).testTag("allBack")) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back", tint = C.text, modifier = Modifier.size(30.dp))
            }
            Text("All camera settings" + if (st.model.isNotEmpty()) " · ${st.model}" else "", color = C.text, fontSize = 20.sp,
                fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
            OutlinedTextField(find, { find = it }, singleLine = true, placeholder = { Text("Find a setting") },
                textStyle = androidx.compose.ui.text.TextStyle(fontSize = 17.sp, color = C.text),
                modifier = Modifier.width(300.dp).testTag("findSetting"))
        }
        val all = st.all
        if (!st.connected) {
            Text("The camera isn't connected.", color = C.dim, fontSize = 17.sp, modifier = Modifier.padding(24.dp))
        } else if (all == null || st.readingAll && all.isEmpty()) {
            Text("Reading every setting from the camera…", color = C.dim, fontSize = 17.sp, modifier = Modifier.padding(24.dp))
        } else {
            val q = find.trim().lowercase()
            val shown = all.filter { q.isEmpty() || it.def.label.lowercase().contains(q) || it.current.lowercase().contains(q) }
            val sections = shown.groupBy { it.def.sectionLabel }
            LazyColumn(Modifier.fillMaxSize().padding(horizontal = 16.dp).testTag("allList")) {
                for ((sec, list) in sections) {
                    item(key = "h_$sec") { SectionTitle(sec) }
                    items(list.chunked(3), key = { row -> "r_" + row.first().def.code }) { row ->
                        Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            for (v in row) Box(Modifier.weight(1f)) { SettingTile(app, v, { picking = it }, wide = true) }
                            repeat(3 - row.size) { Spacer(Modifier.weight(1f)) }
                        }
                    }
                }
                item { Text("Settings with a lock are managed by Snap (SAVE TO, review, live view) or can only be read.",
                    color = C.dim, fontSize = 13.sp, modifier = Modifier.padding(vertical = 16.dp)) }
            }
        }
    }
    picking?.let { p -> SettingPicker(app, st.all?.firstOrNull { it.def.code == p.def.code } ?: p) { picking = null } }
}


/** Live view in place of the pictures: the focus point, tap to move it, zoom, grid. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun LiveViewPanel(app: SnapApp, modifier: Modifier = Modifier) {
    val st by app.tether.state.collectAsState()
    val img by app.tether.live.collectAsState()
    val s by app.settings.flow.collectAsState()
    Column(modifier.background(Color.Black).testTag("livePanel")) {
        FlowRow(Modifier.fillMaxWidth().background(C.panel).padding(8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            for (z in st.liveZooms) {
                val on = z.label == st.liveZoom
                Box(Modifier.height(52.dp).widthIn(min = 72.dp).background(if (on) C.accent else C.raised, RoundedCornerShape(10.dp))
                    .clickable { app.tether.send(Tether.Cmd.LiveZoom(z.value)) }.padding(horizontal = 12.dp)
                    .testTag("zoom_${z.label}"), contentAlignment = Alignment.Center) {
                    Text(if (z.label == "Entire Display") "FIT" else z.label, color = if (on) Color.White else C.text, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                }
            }
            Toggle("GRID", s.lvGrid, "lvGrid") { app.settings.update { it.copy(lvGrid = !it.lvGrid) } }
            Toggle("AF ON TAP", s.lvAfOnTap, "lvAfOnTap") { app.settings.update { it.copy(lvAfOnTap = !it.lvAfOnTap) } }
            BigButton("AF", onClick = { app.tether.send(Tether.Cmd.Autofocus) }, modifier = Modifier.testTag("lvAf"))
            BigButton("SHOOT", primary = true, onClick = { app.tether.send(Tether.Cmd.Shoot) }, modifier = Modifier.testTag("lvShoot"))
            BigButton("Close live view", onClick = { app.tether.send(Tether.Cmd.Live(false)) }, modifier = Modifier.testTag("lvClose"))
        }
        androidx.compose.foundation.layout.BoxWithConstraints(Modifier.fillMaxWidth().weight(1f), contentAlignment = Alignment.Center) {
            val im = img
            if (im == null) {
                Text(if (st.live == "on") "Waiting for the camera's picture…" else "Live view is off", color = C.dim, fontSize = 18.sp)
            } else {
                val bw = im.bitmap.width.toFloat(); val bh = im.bitmap.height.toFloat()
                val scale = minOf(constraints.maxWidth / bw, constraints.maxHeight / bh)
                val dw = with(androidx.compose.ui.platform.LocalDensity.current) { (bw * scale).toDp() }
                val dh = with(androidx.compose.ui.platform.LocalDensity.current) { (bh * scale).toDp() }
                Box(Modifier.size(dw, dh)
                    .androidx_tapper { fx, fy -> if (!im.zoomed) app.tether.send(Tether.Cmd.LiveTap(fx, fy, s.lvAfOnTap)) }
                    .testTag("liveImage")) {
                    androidx.compose.foundation.Image(im.bitmap.asImageBitmap(), "Live view", modifier = Modifier.fillMaxSize())
                    androidx.compose.foundation.Canvas(Modifier.fillMaxSize()) {
                        if (s.lvGrid) for (k in 1..2) {
                            drawLine(Color.White.copy(alpha = 0.5f), androidx.compose.ui.geometry.Offset(size.width * k / 3, 0f),
                                androidx.compose.ui.geometry.Offset(size.width * k / 3, size.height), 1.5f)
                            drawLine(Color.White.copy(alpha = 0.5f), androidx.compose.ui.geometry.Offset(0f, size.height * k / 3),
                                androidx.compose.ui.geometry.Offset(size.width, size.height * k / 3), 1.5f)
                        }
                        if (!im.zoomed && im.afW > 0f) {
                            val w = im.afW * size.width; val h = im.afH * size.height
                            drawRect(if (im.focused) C.ready else C.error,
                                androidx.compose.ui.geometry.Offset(im.afCx * size.width - w / 2, im.afCy * size.height - h / 2),
                                androidx.compose.ui.geometry.Size(w, h), style = androidx.compose.ui.graphics.drawscope.Stroke(4f))
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun Toggle(label: String, on: Boolean, tag: String, onClick: () -> Unit) {
    Box(Modifier.height(52.dp).background(if (on) C.accent else C.raised, RoundedCornerShape(10.dp))
        .border(1.dp, C.border, RoundedCornerShape(10.dp)).clickable(onClick = onClick).padding(horizontal = 14.dp)
        .testTag(tag), contentAlignment = Alignment.Center) {
        Text(label, color = if (on) Color.White else C.text, fontSize = 15.sp, fontWeight = FontWeight.Bold)
    }
}

/** Tap position as fractions of the element. */
private fun Modifier.androidx_tapper(onTap: (Float, Float) -> Unit): Modifier =
    this.pointerInput(Unit) {
        detectTapGestures { o -> onTap(o.x / size.width, o.y / size.height) }
    }

/** BRACKET: shutter or exposure compensation, shots, step, order. */
@Composable
fun BracketDialog(app: SnapApp, onDone: () -> Unit) {
    val s by app.settings.flow.collectAsState()
    AlertDialog(
        onDismissRequest = onDone, containerColor = C.panel,
        title = { Text("Exposure bracket", fontSize = 22.sp, color = C.text) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()).testTag("bracketDialog"), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("Change", color = C.dim, fontSize = 14.sp)
                Segments(listOf("shutter" to "Shutter speed", "ev" to "Exposure comp."), s.bracketParam, "bp") { k -> app.settings.update { it.copy(bracketParam = k) } }
                Text("Shots", color = C.dim, fontSize = 14.sp)
                Segments(listOf(3, 5, 7, 9).map { it.toString() to it.toString() }, s.bracketShots.toString(), "bn") { k -> app.settings.update { it.copy(bracketShots = k.toInt()) } }
                Text("Step (EV)", color = C.dim, fontSize = 14.sp)
                Segments(listOf(0.3, 0.7, 1.0, 1.3, 2.0, 3.0).map { NikonSettings.g(it) to NikonSettings.g(it) }, NikonSettings.g(s.bracketStep), "bs") { k ->
                    app.settings.update { it.copy(bracketStep = k.toDouble()) } }
                Text("Order", color = C.dim, fontSize = 14.sp)
                Segments(listOf("0-+" to "0  −  +", "-0+" to "−  0  +"), s.bracketOrder, "bo") { k -> app.settings.update { it.copy(bracketOrder = k) } }
                Text("Snap sets each value, takes the shot and puts the setting back afterwards.", color = C.dim, fontSize = 13.sp)
            }
        },
        confirmButton = {
            BigButton("SHOOT ${s.bracketShots}", primary = true, modifier = Modifier.testTag("bracketGo"), onClick = {
                app.tether.send(Tether.Cmd.Bracket(s.bracketParam, s.bracketShots, s.bracketStep, s.bracketOrder)); onDone()
            })
        },
        dismissButton = { BigButton("Cancel", onClick = onDone) },
    )
}

@Composable
private fun Segments(options: List<Pair<String, String>>, selected: String, tag: String, onPick: (String) -> Unit) {
    Row(Modifier.fillMaxWidth().background(C.raised, RoundedCornerShape(10.dp)).padding(4.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        for ((k, label) in options) {
            val on = k == selected
            Box(Modifier.weight(1f).height(52.dp).background(if (on) C.accent else Color.Transparent, RoundedCornerShape(8.dp))
                .clickable { onPick(k) }.testTag("${tag}_$k"), contentAlignment = Alignment.Center) {
                Text(label, color = if (on) Color.White else C.text, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
            }
        }
    }
}
