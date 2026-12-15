package app.snap.tether.ui

import app.snap.tether.camera.NikonSettings
import app.snap.tether.camera.Tether
import android.graphics.Bitmap
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandHorizontally
import androidx.compose.animation.shrinkHorizontally
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Fullscreen
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.StarBorder
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.snap.tether.SnapApp
import app.snap.tether.store.Shot
import app.snap.tether.wireless.WlState
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun MainScreen(app: SnapApp, onFullScreen: (Boolean) -> Unit) {
    val session by app.store.session.collectAsState()
    val st by app.wireless.state.collectAsState()
    val settings by app.settings.flow.collectAsState()
    val scope = rememberCoroutineScope()

    var minStars by rememberSaveable { mutableIntStateOf(0) }
    var chrome by rememberSaveable { mutableStateOf(true) }      // bars + pane shown
    var showSettings by rememberSaveable { mutableStateOf(false) }
    var confirmNew by remember { mutableStateOf(false) }
    var focus by remember { mutableStateOf<Focus?>(null) }
    var notice by remember { mutableStateOf<String?>(null) }
    var banner by remember { mutableStateOf<String?>(null) }
    var showAll by rememberSaveable { mutableStateOf(false) }
    var bracketing by remember { mutableStateOf(false) }
    var picking by remember { mutableStateOf<NikonSettings.View?>(null) }
    val cam by app.tether.state.collectAsState()

    val shots = remember(session.shots, minStars) { session.shots.filter { it.rating >= minStars } }
    val pager = rememberPagerState { shots.size }
    val current: Shot? = shots.getOrNull(pager.currentPage)

    LaunchedEffect(chrome) { onFullScreen(!chrome) }
    // a new shot: show it (Settings: "Show each new shot as it arrives")
    LaunchedEffect(Unit) {
        app.wireless.arrived.collect { shot ->
            if (!app.settings.now.autoShow || focus != null) return@collect
            delay(50)
            val list = app.store.current.shots.filter { it.rating >= minStars }
            val i = list.indexOfFirst { it.id == shot.id }
            if (i >= 0) pager.scrollToPage(i)
        }
    }
    LaunchedEffect(Unit) {
        app.tether.arrived.collect { id ->
            if (!app.settings.now.autoShow || focus != null) return@collect
            delay(50)
            val list = app.store.current.shots.filter { it.rating >= minStars }
            val i = list.indexOfFirst { it.id == id }
            if (i >= 0) pager.scrollToPage(i)
        }
    }
    LaunchedEffect(Unit) { app.wireless.notice.collect { notice = it } }
    // camera messages: a banner that goes by itself (a dialog would get in the way of shooting)
    LaunchedEffect(Unit) { app.tether.notices.collect { banner = it } }
    LaunchedEffect(banner) { if (banner != null) { delay(6000); banner = null } }
    // a camera turns up: show its side of the pane
    LaunchedEffect(cam.phase) {
        if (cam.phase == Tether.Phase.CONNECTED || cam.phase == Tether.Phase.FOUND)
            app.settings.update { it.copy(paneTab = "camera") }
    }
    LaunchedEffect(shots.size) {
        if (pager.currentPage >= shots.size && shots.isNotEmpty()) pager.scrollToPage(shots.size - 1)
    }

    if (showSettings) {
        SettingsScreen(app, onBack = { showSettings = false })
        return
    }
    if (showAll) {
        AllSettingsScreen(app, onBack = { showAll = false })
        return
    }

    Row(Modifier.fillMaxSize().background(C.bg).windowInsetsPadding(WindowInsets.safeDrawing)) {
        Column(Modifier.weight(1f).fillMaxHeight()) {
            if (chrome) TopBar(st, cam, session.folder, onFull = { chrome = false; focus = null },
                onSettings = { showSettings = true })
            Box(Modifier.weight(1f).fillMaxWidth()) {
                Viewer(shots, pager, app.images, focus, onFocus = { focus = it },
                    onTap = { chrome = !chrome }, modifier = Modifier.fillMaxSize())
                if (cam.live != "off") LiveViewPanel(app, Modifier.fillMaxSize())
                if (chrome && !settings.paneOpen) {
                    // the pane's handle on the right edge
                    Box(
                        Modifier.align(Alignment.CenterEnd).size(44.dp, 120.dp)
                            .background(C.panel, RoundedCornerShape(topStart = 12.dp, bottomStart = 12.dp))
                            .border(BorderStroke(1.dp, C.border), RoundedCornerShape(topStart = 12.dp, bottomStart = 12.dp))
                            .clickable { app.settings.update { it.copy(paneOpen = true) } }
                            .testTag("paneOpen"),
                        contentAlignment = Alignment.Center,
                    ) {
                        Column(horizontalAlignment = Alignment.CenterHorizontally) {
                            Icon(Icons.Filled.ChevronLeft, null, tint = C.text, modifier = Modifier.size(28.dp))
                            Dot(if (cam.connected) C.ready else C.forState(st.state), 12)
                        }
                    }
                }
                banner?.let { b ->
                    Box(
                        Modifier.align(Alignment.BottomCenter).padding(16.dp).widthIn(max = 640.dp)
                            .background(C.panel.copy(alpha = 0.95f), RoundedCornerShape(12.dp))
                            .border(BorderStroke(1.dp, C.warn), RoundedCornerShape(12.dp))
                            .clickable { banner = null }.padding(16.dp).testTag("banner"),
                    ) { Text(b, color = C.text, fontSize = 17.sp) }
                }
            }
            if (chrome) {
                StarBar(current, shots.size, pager.currentPage, onRate = { r ->
                    val s = current ?: return@StarBar
                    scope.launch { app.store.setRating(s.id, if (s.rating == r) 0 else r) }
                })
                Filmstrip(shots, pager.currentPage, minStars, app.images,
                    onFilter = { minStars = it; scope.launch { pager.scrollToPage(0) } },
                    onPick = { i -> scope.launch { focus = null; pager.scrollToPage(i) } })
            }
        }
        AnimatedVisibility(chrome && settings.paneOpen, enter = expandHorizontally(), exit = shrinkHorizontally()) {
            Pane(app, st, settings.paneTab, onClose = { app.settings.update { it.copy(paneOpen = false) } },
                onNewSession = { confirmNew = true }, onSettings = { showSettings = true },
                onAllSettings = { showAll = true }, onPick = { picking = it }, onBracket = { bracketing = true })
        }
    }

    if (confirmNew) {
        val connected = st.state == "connected"
        AlertDialog(
            onDismissRequest = { confirmNew = false },
            title = { Text("Start a new session?", fontSize = 22.sp) },
            text = {
                Text(if (connected) "Snap starts a new folder and clears the wireless device for the next shoot. " +
                        "The shots already on this tablet stay where they are."
                     else "Snap starts a new folder. The wireless device isn't connected, so it won't be cleared.",
                    fontSize = 17.sp)
            },
            confirmButton = {
                BigButton("NEW SESSION", primary = true, modifier = Modifier.testTag("confirmNew"), onClick = {
                    confirmNew = false
                    scope.launch {
                        if (connected) app.wireless.clearDevice { app.store.newSession() } else app.store.newSession()
                        minStars = 0
                        pager.scrollToPage(0)
                    }
                })
            },
            dismissButton = { BigButton("Cancel", onClick = { confirmNew = false }) },
            containerColor = C.panel,
        )
    }
    if (bracketing) BracketDialog(app) { bracketing = false }
    picking?.let { p ->
        val fresh = cam.quick.firstOrNull { it.def.code == p.def.code } ?: p
        SettingPicker(app, fresh) { picking = null }
    }
    notice?.let { n ->
        AlertDialog(onDismissRequest = { notice = null }, text = { Text(n, fontSize = 17.sp) },
            confirmButton = { BigButton("OK", primary = true, onClick = { notice = null }) }, containerColor = C.panel)
    }
}

@Composable
private fun TopBar(st: WlState, cam: Tether.State, folder: String, onFull: () -> Unit, onSettings: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().height(60.dp).background(C.panel).padding(horizontal = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val useCam = cam.connected || st.state != "connected" && cam.phase != Tether.Phase.NONE
        Dot(if (useCam) camColor(cam) else C.forState(st.state))
        Spacer(Modifier.width(10.dp))
        Text(if (useCam) camWord(cam) + (if (cam.connected) "  ·  ${cam.model}" + (cam.battery?.let { "  ·  $it%" } ?: "") else "")
             else stateWord(st) + (st.camera?.takeIf { st.state == "connected" }?.let { "  ·  $it" } ?: ""), color = C.text, fontSize = 17.sp,
            fontWeight = FontWeight.SemiBold, maxLines = 1, modifier = Modifier.testTag("topState"))
        Spacer(Modifier.width(20.dp))
        Text(folder, color = C.dim, fontSize = 15.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).testTag("sessionName"))
        IconButton(onClick = onFull, modifier = Modifier.size(TOUCH).testTag("fullScreen")) {
            Icon(Icons.Filled.Fullscreen, "Full screen", tint = C.text, modifier = Modifier.size(30.dp))
        }
        IconButton(onClick = onSettings, modifier = Modifier.size(TOUCH).testTag("settingsBtn")) {
            Icon(Icons.Filled.Settings, "Settings", tint = C.text, modifier = Modifier.size(28.dp))
        }
    }
}

fun stateWord(st: WlState) = when (st.state) {
    "connected" -> "Connected"
    "connecting" -> "Connecting…"
    "waiting" -> "Trying again…"
    "error" -> "Can't connect"
    else -> "Not connected"
}

@Composable
private fun StarBar(shot: Shot?, count: Int, index: Int, onRate: (Int) -> Unit) {
    Row(
        Modifier.fillMaxWidth().height(76.dp).background(C.panel).padding(horizontal = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(shot?.name ?: "No shots yet", color = C.text, fontSize = 17.sp, maxLines = 1,
                overflow = TextOverflow.Ellipsis, modifier = Modifier.testTag("shotName"))
            if (count > 0) Text("${index + 1} of $count", color = C.dim, fontSize = 14.sp)
        }
        val r = shot?.rating ?: 0
        Box(
            Modifier.size(64.dp).padding(4.dp).background(C.raised, RoundedCornerShape(10.dp))
                .clickable(enabled = shot != null) { onRate(0) }.testTag("star0"),
            contentAlignment = Alignment.Center,
        ) { Icon(Icons.Filled.Close, "No stars", tint = if (shot != null) C.text else C.dim, modifier = Modifier.size(30.dp)) }
        for (n in 1..4) {
            Box(
                Modifier.size(72.dp).padding(4.dp)
                    .background(if (n <= r) C.star.copy(alpha = 0.18f) else C.raised, RoundedCornerShape(10.dp))
                    .clickable(enabled = shot != null) { onRate(n) }.testTag("star$n"),
                contentAlignment = Alignment.Center,
            ) {
                Icon(if (n <= r) Icons.Filled.Star else Icons.Filled.StarBorder, "$n stars",
                    tint = if (n <= r) C.star else C.dim, modifier = Modifier.size(40.dp))
            }
        }
    }
}

@Composable
private fun Filmstrip(
    shots: List<Shot>, current: Int, minStars: Int, images: Images,
    onFilter: (Int) -> Unit, onPick: (Int) -> Unit,
) {
    val list = rememberLazyListState()
    LaunchedEffect(current, shots.size) { if (shots.isNotEmpty()) list.animateScrollToItem(maxOf(0, current - 3)) }
    Row(Modifier.fillMaxWidth().height(112.dp).background(C.bg).padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.width(132.dp).padding(horizontal = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            val labels = listOf("All", "★1+", "★2+", "★3+", "★4")
            for (row in listOf(listOf(0, 1, 2), listOf(3, 4))) {
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    for (k in row) {
                        val on = minStars == k
                        Box(
                            Modifier.size(width = 36.dp, height = 46.dp)
                                .background(if (on) C.accent else C.raised, RoundedCornerShape(8.dp))
                                .clickable { onFilter(k) }.testTag("filter$k"),
                            contentAlignment = Alignment.Center,
                        ) { Text(labels[k], color = if (on) androidx.compose.ui.graphics.Color.White else C.text, fontSize = 12.sp) }
                    }
                }
            }
        }
        LazyRow(state = list, horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.weight(1f)) {
            itemsIndexed(shots, key = { _, s -> s.id }) { i, s ->
                val bmp by produceState<Bitmap?>(images.cachedThumb(s.uri), s.uri) { value = images.thumb(s.uri) }
                Box(
                    Modifier.size(width = 136.dp, height = 100.dp)
                        .border(if (i == current) 3.dp else 1.dp, if (i == current) C.accent else C.border, RoundedCornerShape(6.dp))
                        .padding(3.dp)
                        .clickable { onPick(i) }
                        .testTag("thumb$i"),
                ) {
                    bmp?.let {
                        Image(it.asImageBitmap(), s.name, contentScale = ContentScale.Fit, modifier = Modifier.fillMaxSize())
                    }
                    if (s.rating > 0) {
                        Text("★".repeat(s.rating), color = C.star, fontSize = 13.sp,
                            modifier = Modifier.align(Alignment.BottomStart)
                                .background(C.bg.copy(alpha = 0.7f), RoundedCornerShape(4.dp)).padding(horizontal = 4.dp))
                    }
                }
            }
        }
    }
}

@Composable
private fun Pane(
    app: SnapApp, st: WlState, tab: String, onClose: () -> Unit, onNewSession: () -> Unit, onSettings: () -> Unit,
    onAllSettings: () -> Unit, onPick: (NikonSettings.View) -> Unit, onBracket: () -> Unit,
) {
    val cam by app.tether.state.collectAsState()
    Column(
        Modifier.width(320.dp).fillMaxHeight().background(C.panel)
            .border(BorderStroke(1.dp, C.border))
            .verticalScroll(rememberScrollState())
            .padding(14.dp)
            .testTag("wirelessPane"),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            for ((k, label, dot) in listOf(Triple("camera", "CAMERA", camColor(cam)), Triple("wireless", "WIRELESS", C.forState(st.state)))) {
                val on = tab == k
                Row(
                    Modifier.weight(1f).height(48.dp).background(if (on) C.raised else C.panel, RoundedCornerShape(10.dp))
                        .border(1.dp, if (on) C.accent else C.border, RoundedCornerShape(10.dp))
                        .clickable { app.settings.update { it.copy(paneTab = k) } }.testTag("tab_$k"),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center,
                ) {
                    Dot(dot, 10); Spacer(Modifier.width(6.dp))
                    Text(label, color = if (on) C.text else C.dim, fontSize = 14.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.sp)
                }
            }
            IconButton(onClick = onClose, modifier = Modifier.size(TOUCH).testTag("paneClose")) {
                Icon(Icons.Filled.ChevronRight, "Tuck the pane away", tint = C.text, modifier = Modifier.size(30.dp))
            }
        }
        if (tab == "camera") CameraPaneBody(app, onAllSettings, onPick, onBracket) else WirelessPaneBody(app, st)
        BigButton(if (st.clearing) "CLEARING THE DEVICE…" else "NEW SESSION", onClick = onNewSession,
            enabled = !st.clearing, modifier = Modifier.fillMaxWidth().testTag("newSession"))
        BigButton("Settings…", icon = Icons.Filled.Settings, onClick = onSettings,
            modifier = Modifier.fillMaxWidth().testTag("paneSettings"))
    }
}

@Composable
private fun WirelessPaneBody(app: SnapApp, st: WlState) {
    val settings by app.settings.flow.collectAsState()
    var address by remember(settings.host, settings.port) {
        mutableStateOf(if (settings.host.isEmpty()) "" else "${settings.host}:${settings.port}")
    }
    val now by produceState(System.currentTimeMillis()) { while (true) { value = System.currentTimeMillis(); delay(1000) } }
    val hideKeyboard = rememberHideKeyboard()
    fun go() { hideKeyboard(); app.wireless.connect(address) }
    run {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Dot(C.forState(st.state), 16)
            Spacer(Modifier.width(10.dp))
            Text(stateWord(st), color = C.text, fontSize = 21.sp, fontWeight = FontWeight.SemiBold,
                modifier = Modifier.testTag("paneState"))
        }
        if (st.state == "connected") {
            Text("${st.kind} · ${st.host}:${st.port}", color = C.dim, fontSize = 14.sp)
            Text("Camera: ${st.camera ?: "none"}", color = C.text, fontSize = 15.sp)
        } else {
            Text(st.message, color = C.dim, fontSize = 14.sp)
        }
        if (st.state != "connected" && st.state != "connecting") {
            OutlinedTextField(
                value = address, onValueChange = { address = it }, singleLine = true,
                label = { Text("Device address") }, placeholder = { Text("192.168.8.1:8000") },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                keyboardActions = KeyboardActions(onGo = { go() }),
                textStyle = androidx.compose.ui.text.TextStyle(fontSize = 18.sp, color = C.text),
                modifier = Modifier.fillMaxWidth().testTag("paneAddress"),
            )
            BigButton("CONNECT", primary = true, onClick = { go() },
                modifier = Modifier.fillMaxWidth().testTag("paneConnect"))
        }
        // the counts
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Stat("Received", st.received, Modifier.weight(1f))
            Stat("On device", st.onDevice, Modifier.weight(1f))
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Stat("Not brought in", st.earlier, Modifier.weight(1f), warn = st.earlier > 0)
            Stat("Downloading", st.downloading, Modifier.weight(1f))
        }
        if (st.failed > 0) Text("${st.failed} couldn't be fetched (tried again on reconnect)", color = C.warn, fontSize = 13.sp)
        if (st.state == "connected" && st.lastHeard > 0 && now - st.lastHeard >= 10_000) {
            Text("Last heard from it ${(now - st.lastHeard) / 1000} s ago",
                color = if (now - st.lastHeard >= 30_000) C.warn else C.dim, fontSize = 14.sp)
        }
        if (st.earlier > 0) {
            BigButton("BRING IN ${st.earlier}", primary = true, onClick = { app.wireless.bringInEarlier() },
                modifier = Modifier.fillMaxWidth().testTag("bringIn"))
        }
        if (st.state == "connected" || st.state == "waiting" || st.state == "connecting") {
            BigButton("Disconnect", onClick = { app.wireless.disconnect() }, modifier = Modifier.fillMaxWidth().testTag("paneDisconnect"))
        }
    }
}

@Composable
private fun Stat(label: String, n: Int, modifier: Modifier, warn: Boolean = false) {
    Column(modifier.background(C.raised, RoundedCornerShape(10.dp)).padding(10.dp)) {
        Text(n.toString(), color = if (warn) C.warn else C.text, fontSize = 26.sp, fontWeight = FontWeight.SemiBold)
        Text(label, color = C.dim, fontSize = 13.sp, maxLines = 1)
    }
}
