package app.snap.tether.ui

import android.graphics.Bitmap
import android.graphics.Rect
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.PagerState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.snap.tether.store.Shot
import kotlin.math.max
import kotlin.math.min

/** Where a 100% check is open. */
data class Focus(val shot: Shot, val fx: Float, val fy: Float)

@Composable
fun Viewer(
    shots: List<Shot>,
    pager: PagerState,
    images: Images,
    focus: Focus?,
    onFocus: (Focus?) -> Unit,
    onTap: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var zoomed by remember { mutableStateOf(false) }
    Box(modifier.background(C.bg).testTag("viewer")) {
        if (shots.isEmpty()) {
            Text("Shots appear here as they arrive from the wireless device.", color = C.dim, fontSize = 18.sp,
                modifier = Modifier.align(Alignment.Center).padding(32.dp))
        } else {
            HorizontalPager(
                state = pager,
                userScrollEnabled = !zoomed && focus == null,
                key = { i -> shots.getOrNull(i)?.id ?: i },
                modifier = Modifier.fillMaxSize(),
            ) { i ->
                val shot = shots.getOrNull(i) ?: return@HorizontalPager
                ShotPage(shot, images, isCurrent = i == pager.currentPage,
                    onZoomed = { if (i == pager.currentPage) zoomed = it },
                    onDoubleTap = { fx, fy -> onFocus(Focus(shot, fx, fy)) },
                    onTap = onTap)
            }
        }
        if (focus != null) FocusView(focus, images, onClose = { onFocus(null) })
    }
}

@Composable
private fun ShotPage(
    shot: Shot,
    images: Images,
    isCurrent: Boolean,
    onZoomed: (Boolean) -> Unit,
    onDoubleTap: (Float, Float) -> Unit,
    onTap: () -> Unit,
) {
    var box by remember { mutableStateOf(IntSize.Zero) }
    var scale by remember(shot.id) { mutableStateOf(1f) }
    var offset by remember(shot.id) { mutableStateOf(Offset.Zero) }
    LaunchedEffect(isCurrent) { if (!isCurrent) { scale = 1f; offset = Offset.Zero } }
    val bmp by produceState<Bitmap?>(images.cachedScreen(shot.uri, box.width, box.height), shot.uri, box) {
        if (box.width > 0) value = images.screen(shot.uri, box.width, box.height)
    }
    // the picture's rectangle in the box at scale 1
    fun fit(): Pair<Float, Float> {
        val b = bmp ?: return box.width.toFloat() to box.height.toFloat()
        val s = min(box.width / b.width.toFloat(), box.height / b.height.toFloat())
        return b.width * s to b.height * s
    }
    fun clamp(o: Offset, sc: Float): Offset {
        val (w, h) = fit()
        val mx = max(0f, (w * sc - box.width) / 2f)
        val my = max(0f, (h * sc - box.height) / 2f)
        return Offset(o.x.coerceIn(-mx, mx), o.y.coerceIn(-my, my))
    }
    Box(
        Modifier
            .fillMaxSize()
            .onSizeChanged { box = it }
            .pointerInput(shot.id) {
                detectTapGestures(
                    onTap = { onTap() },
                    onDoubleTap = { p ->
                        if (scale > 1.01f) {
                            scale = 1f; offset = Offset.Zero; onZoomed(false)
                        } else {
                            val (w, h) = fit()
                            val left = (box.width - w) / 2f; val top = (box.height - h) / 2f
                            val fx = ((p.x - left) / w).coerceIn(0f, 1f)
                            val fy = ((p.y - top) / h).coerceIn(0f, 1f)
                            onDoubleTap(fx, fy)
                        }
                    },
                )
            }
            .pointerInput(shot.id) {
                // two fingers zoom; one finger pans only when zoomed (otherwise the pager swipes)
                awaitEachGesture {
                    awaitFirstDown(requireUnconsumed = false)
                    do {
                        val ev = awaitPointerEvent()
                        val fingers = ev.changes.count { it.pressed }
                        if (fingers > 1 || scale > 1.01f) {
                            val z = ev.calculateZoom()
                            val pan = ev.calculatePan()
                            val ns = (scale * z).coerceIn(1f, 8f)
                            offset = clamp(offset + pan, ns)
                            scale = ns
                            onZoomed(scale > 1.01f)
                            ev.changes.forEach { if (it.positionChanged()) it.consume() }
                        }
                    } while (ev.changes.any { it.pressed })
                    if (scale <= 1.01f) { scale = 1f; offset = Offset.Zero; onZoomed(false) }
                }
            },
    ) {
        val b = bmp
        if (b != null) {
            Image(
                bitmap = b.asImageBitmap(),
                contentDescription = shot.name,
                contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxSize().graphicsLayer {
                    scaleX = scale; scaleY = scale; translationX = offset.x; translationY = offset.y
                },
            )
        } else {
            Text("Loading…", color = C.dim, modifier = Modifier.align(Alignment.Center))
        }
    }
}

/** 100%: the full-size pixels around the spot that was double-tapped; drag to look around. */
@Composable
private fun FocusView(f: Focus, images: Images, onClose: () -> Unit) {
    var box by remember { mutableStateOf(IntSize.Zero) }
    val crop by produceState<Pair<Bitmap, Rect>?>(null, f, box) {
        if (box.width <= 0) return@produceState
        val info = images.info(f.shot.uri) ?: return@produceState
        value = images.crop(f.shot.uri, info, f.fx, f.fy, (box.width * 2.2f).toInt(), (box.height * 2.2f).toInt())
    }
    var pan by remember(f) { mutableStateOf(Offset.Zero) }
    val density = LocalDensity.current
    Box(
        Modifier
            .fillMaxSize()
            .background(C.bg)
            .testTag("focusView")
            .onSizeChanged { box = it }
            .pointerInput(f) { detectTapGestures(onDoubleTap = { onClose() }, onTap = { onClose() }) }
            .pointerInput(f, crop) {
                detectDragGestures { ch, d ->
                    ch.consume()
                    val c = crop?.first ?: return@detectDragGestures
                    val mx = max(0f, (c.width - box.width) / 2f)
                    val my = max(0f, (c.height - box.height) / 2f)
                    pan = Offset((pan.x + d.x).coerceIn(-mx, mx), (pan.y + d.y).coerceIn(-my, my))
                }
            },
        contentAlignment = Alignment.Center,
    ) {
        val c = crop
        if (c != null) {
            // 1 picture pixel = 1 screen pixel
            val w = with(density) { c.first.width.toDp() }
            val h = with(density) { c.first.height.toDp() }
            Image(
                bitmap = c.first.asImageBitmap(), contentDescription = "100%",
                contentScale = ContentScale.FillBounds,
                modifier = Modifier.requiredSize(w, h).graphicsLayer { translationX = pan.x; translationY = pan.y },
            )
        } else {
            Text("Loading 100%…", color = C.dim, fontSize = 18.sp)
        }
        Text("100%  ·  drag to look around  ·  tap to go back", color = C.text, fontSize = 15.sp,
            modifier = Modifier.align(Alignment.TopStart).padding(12.dp)
                .background(C.bg.copy(alpha = 0.75f), RoundedCornerShape(8.dp)).padding(horizontal = 12.dp, vertical = 8.dp))
    }
}
