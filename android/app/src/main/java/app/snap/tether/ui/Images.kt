package app.snap.tether.ui

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.BitmapRegionDecoder
import android.graphics.ImageDecoder
import android.graphics.Matrix
import android.graphics.Rect
import android.net.Uri
import android.util.LruCache
import android.util.Size
import androidx.exifinterface.media.ExifInterface
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/** Bitmaps for the filmstrip (small), the viewer (screen size) and the 100% check (a crop). */
class Images(private val ctx: Context) {
    private val thumbs = object : LruCache<String, Bitmap>(16 * 1024 * 1024) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount
    }
    private val screens = object : LruCache<String, Bitmap>(48 * 1024 * 1024) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount
    }
    /** Big JPEGs take a lot of memory while they decode: two at a time at most. */
    private val decoding = Semaphore(2)

    /** One size for every shot: the screen's longest side (a resize or an animation never decodes again). */
    private val screenMax: Int
        get() = ctx.resources.displayMetrics.let { max(it.widthPixels, it.heightPixels) }.coerceIn(800, 3000)

    fun cachedThumb(uri: String): Bitmap? = thumbs.get(uri)
    fun cachedScreen(uri: String): Bitmap? = screens.get(uri)

    suspend fun thumb(uri: String): Bitmap? = thumbs.get(uri) ?: decoding.withPermit {
        withContext(Dispatchers.IO) {
            thumbs.get(uri) ?: (runCatching {
                ctx.contentResolver.loadThumbnail(Uri.parse(uri), Size(320, 320), null)
            }.getOrNull() ?: runCatching {
                // previews kept by the app (RAW-only shots) aren't in the media index
                ImageDecoder.decodeBitmap(ImageDecoder.createSource(ctx.contentResolver, Uri.parse(uri))) { dec, info, _ ->
                    val s = min(1.0, 320.0 / max(info.size.width, info.size.height))
                    dec.setTargetSize(max(1, (info.size.width * s).roundToInt()), max(1, (info.size.height * s).roundToInt()))
                    dec.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                }
            }.getOrNull())?.also { thumbs.put(uri, it) }
        }
    }

    /** The whole picture, upright, its longest side the screen's longest side. */
    suspend fun screen(uri: String): Bitmap? = screens.get(uri) ?: decoding.withPermit {
        withContext(Dispatchers.IO) {
            screens.get(uri) ?: runCatching {
                val m = screenMax
                val src = ImageDecoder.createSource(ctx.contentResolver, Uri.parse(uri))
                ImageDecoder.decodeBitmap(src) { dec, info, _ ->
                    val iw = info.size.width; val ih = info.size.height
                    val s = min(1.0, m.toDouble() / max(iw, ih))
                    dec.setTargetSize(max(1, (iw * s).roundToInt()), max(1, (ih * s).roundToInt()))
                    dec.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                }
            }.getOrNull()?.also { screens.put(uri, it) }
        }
    }

    /** Full-size dimensions as shown (upright). */
    data class Info(val rawW: Int, val rawH: Int, val orientation: Int) {
        val swapped get() = orientation in listOf(5, 6, 7, 8)
        val shownW get() = if (swapped) rawH else rawW
        val shownH get() = if (swapped) rawW else rawH
    }

    suspend fun info(uri: String): Info? = withContext(Dispatchers.IO) {
        runCatching {
            val cr = ctx.contentResolver
            val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            cr.openInputStream(Uri.parse(uri))!!.use { BitmapFactory.decodeStream(it, null, o) }
            val orient = cr.openInputStream(Uri.parse(uri))!!.use {
                ExifInterface(it).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
            }
            Info(o.outWidth, o.outHeight, orient)
        }.getOrNull()
    }

    /**
     * A 1:1 crop of the full-size picture, upright, centred on (fx, fy) -- fractions of
     * the shown picture -- and about w x h pixels. Returns the crop and where it sits
     * in the shown picture (pixels).
     */
    suspend fun crop(uri: String, info: Info, fx: Float, fy: Float, w: Int, h: Int): Pair<Bitmap, Rect>? =
        decoding.withPermit { withContext(Dispatchers.IO) {
            runCatching {
                val sw = info.shownW; val sh = info.shownH
                val cw = min(w, sw); val ch = min(h, sh)
                val left = (fx * sw - cw / 2f).roundToInt().coerceIn(0, sw - cw)
                val top = (fy * sh - ch / 2f).roundToInt().coerceIn(0, sh - ch)
                val shown = Rect(left, top, left + cw, top + ch)
                val raw = shownToRaw(shown, info)
                val dec = ctx.contentResolver.openInputStream(Uri.parse(uri))!!.use {
                    @Suppress("DEPRECATION") BitmapRegionDecoder.newInstance(it, false)
                }!!
                val bmp = try { dec.decodeRegion(raw, BitmapFactory.Options()) } finally { dec.recycle() }
                val deg = when (info.orientation) { 6 -> 90f; 3 -> 180f; 8 -> 270f; else -> 0f }
                val up = if (deg == 0f) bmp else Bitmap.createBitmap(bmp, 0, 0, bmp.width, bmp.height,
                    Matrix().apply { postRotate(deg) }, true)
                if (up !== bmp) bmp.recycle()
                up to shown
            }.getOrNull()
        } }

    /** A rectangle of the upright picture -> the same pixels in the file's own layout. */
    private fun shownToRaw(r: Rect, i: Info): Rect = when (i.orientation) {
        6 -> Rect(r.top, i.rawH - r.right, r.bottom, i.rawH - r.left)        // shown = raw turned 90 clockwise
        8 -> Rect(i.rawW - r.bottom, r.left, i.rawW - r.top, r.right)        // shown = raw turned 90 anticlockwise
        3 -> Rect(i.rawW - r.right, i.rawH - r.bottom, i.rawW - r.left, i.rawH - r.top)
        else -> Rect(r)
    }

    fun forget(uri: String) {
        thumbs.remove(uri)
        screens.remove(uri)
    }
}
