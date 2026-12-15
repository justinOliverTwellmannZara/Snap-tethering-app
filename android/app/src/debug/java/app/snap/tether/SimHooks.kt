package app.snap.tether

import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import app.snap.tether.camera.PtpIo
import app.snap.tether.camera.SimNikon
import app.snap.tether.camera.Tether
import java.io.ByteArrayOutputStream

/**
 * Debug builds only: a simulated camera on the "USB port", for the tablet tests.
 *   adb shell am start -n app.snap.tether/.MainActivity --es simcamera d810   (or z8)
 */
object SimHooks {
    @Volatile var sim: SimNikon? = null
    @Volatile var plugged = false

    fun apply(app: SnapApp, intent: Intent?) {
        val which = intent?.getStringExtra("simcamera") ?: return
        val product = if (which.equals("z8", true)) 0x0451 else 0x0436
        plugIn(app, product)
    }

    fun plugIn(app: SnapApp, product: Int) {
        sim = SimNikon(product, ::jpeg)
        plugged = true
        app.tether.linkFactory = object : Tether.LinkFactory {
            override fun available() = if (plugged) listOf(Tether.Candidate("sim", product, if (product == 0x0451) "Z 8" else "D810")) else emptyList()
            override fun hasPermission(c: Tether.Candidate) = true
            override suspend fun ask(c: Tether.Candidate) = true
            override fun open(c: Tether.Candidate): PtpIo? = sim?.also { it.unplugged = false; it.sessionOpen = false }
        }
        app.tether.scan(userAsked = true)
    }

    fun unplug() { plugged = false; sim?.unplugged = true }

    fun jpeg(n: Int): ByteArray {
        val b = Bitmap.createBitmap(1800, 1200, Bitmap.Config.ARGB_8888)
        val c = Canvas(b)
        c.drawColor(Color.rgb(40 + n * 37 % 180, 70, 120 + n * 23 % 120))
        val p = Paint().apply { color = Color.WHITE; textSize = 260f; isAntiAlias = true }
        c.drawText(if (n == 0) "LIVE" else "#$n", 120f, 700f, p)
        val out = ByteArrayOutputStream()
        b.compress(Bitmap.CompressFormat.JPEG, 90, out)
        b.recycle()
        return out.toByteArray()
    }
}
