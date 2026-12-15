package app.snap.tether.store

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONArray

/** Everything Settings changes, kept on the tablet. */
data class Settings(
    val host: String = "",
    val port: Int = 8000,
    val portGiven: Boolean = false,
    val recent: List<String> = emptyList(),
    val autoConnect: Boolean = true,
    val earlier: String = "offer",          // offer | all | none
    val pollSec: Double = 0.25,
    val retrySec: Double = 3.0,
    val pattern: String = Names.DEFAULT_PATTERN,
    val job: String = "",
    val prefix: String = "",
    val autoShow: Boolean = true,
    val keepScreenOn: Boolean = true,
    val paneOpen: Boolean = true,
    // camera on a cable
    val saveTo: String = "both",            // card | both | tablet
    val lcdReview: Boolean = true,          // review on camera screen
    val lcdHoldSec: Double = 8.0,
    val memoryPrefix: String = "SNAP",      // shots straight to the tablet: SNAP_0001...
    val memoryCounter: Int = 0,
    val cameraAutoConnect: Boolean = true,
    val cameraPaneOpen: Boolean = true,
    val quick: List<String> = DEFAULT_QUICK,
    val paneTab: String = "wireless",       // camera | wireless
    val volumeShutter: Boolean = true,      // the tablet's volume buttons fire the shutter
    val lvGrid: Boolean = false,
    val lvAfOnTap: Boolean = true,
    val bracketParam: String = "shutter",   // shutter | ev
    val bracketShots: Int = 3,
    val bracketStep: Double = 1.0,
    val bracketOrder: String = "0-+",
) {
    companion object {
        val DEFAULT_QUICK = listOf("iso", "f-number", "shutterspeed", "exposurecompensation", "whitebalance",
            "d01e", "imagequality", "exposuremetermode", "focusmode", "autoiso")
    }
}

class SettingsStore(ctx: Context) {
    private val sp = ctx.getSharedPreferences("snap", Context.MODE_PRIVATE)
    private val _flow = MutableStateFlow(load())
    val flow: StateFlow<Settings> = _flow
    val now: Settings get() = _flow.value

    private fun load(): Settings {
        val d = Settings()
        val recent = runCatching {
            val a = JSONArray(sp.getString("recent", "[]"))
            List(a.length()) { a.getString(it) }
        }.getOrDefault(emptyList())
        return Settings(
            host = sp.getString("host", d.host) ?: "",
            port = sp.getInt("port", d.port),
            portGiven = sp.getBoolean("portGiven", d.portGiven),
            recent = recent,
            autoConnect = sp.getBoolean("autoConnect", d.autoConnect),
            earlier = sp.getString("earlier", d.earlier)?.takeIf { it in listOf("offer", "all", "none") } ?: d.earlier,
            pollSec = sp.getFloat("pollSec", d.pollSec.toFloat()).toDouble(),
            retrySec = sp.getFloat("retrySec", d.retrySec.toFloat()).toDouble(),
            pattern = sp.getString("pattern", d.pattern) ?: d.pattern,
            job = sp.getString("job", d.job) ?: "",
            prefix = sp.getString("prefix", d.prefix) ?: "",
            autoShow = sp.getBoolean("autoShow", d.autoShow),
            keepScreenOn = sp.getBoolean("keepScreenOn", d.keepScreenOn),
            paneOpen = sp.getBoolean("paneOpen", d.paneOpen),
            saveTo = sp.getString("saveTo", d.saveTo)?.takeIf { it in listOf("card", "both", "tablet") } ?: d.saveTo,
            lcdReview = sp.getBoolean("lcdReview", d.lcdReview),
            lcdHoldSec = sp.getFloat("lcdHoldSec", d.lcdHoldSec.toFloat()).toDouble(),
            memoryPrefix = sp.getString("memoryPrefix", d.memoryPrefix) ?: d.memoryPrefix,
            memoryCounter = sp.getInt("memoryCounter", 0),
            cameraAutoConnect = sp.getBoolean("cameraAutoConnect", d.cameraAutoConnect),
            cameraPaneOpen = sp.getBoolean("cameraPaneOpen", d.cameraPaneOpen),
            quick = runCatching { val a = JSONArray(sp.getString("quick", null)); List(a.length()) { a.getString(it) } }
                .getOrDefault(d.quick),
            paneTab = sp.getString("paneTab", d.paneTab) ?: d.paneTab,
            volumeShutter = sp.getBoolean("volumeShutter", d.volumeShutter),
            lvGrid = sp.getBoolean("lvGrid", d.lvGrid),
            lvAfOnTap = sp.getBoolean("lvAfOnTap", d.lvAfOnTap),
            bracketParam = sp.getString("bracketParam", d.bracketParam) ?: d.bracketParam,
            bracketShots = sp.getInt("bracketShots", d.bracketShots),
            bracketStep = sp.getFloat("bracketStep", d.bracketStep.toFloat()).toDouble(),
            bracketOrder = sp.getString("bracketOrder", d.bracketOrder) ?: d.bracketOrder,
        )
    }

    fun update(change: (Settings) -> Settings) {
        val s = change(_flow.value).let {
            it.copy(
                pollSec = it.pollSec.coerceIn(0.1, 5.0),
                retrySec = it.retrySec.coerceIn(1.0, 15.0),
                lcdHoldSec = it.lcdHoldSec.coerceIn(0.0, 30.0),
                recent = it.recent.distinct().take(6),
            )
        }
        _flow.value = s
        sp.edit()
            .putString("host", s.host).putInt("port", s.port).putBoolean("portGiven", s.portGiven)
            .putString("recent", JSONArray(s.recent).toString())
            .putBoolean("autoConnect", s.autoConnect).putString("earlier", s.earlier)
            .putFloat("pollSec", s.pollSec.toFloat()).putFloat("retrySec", s.retrySec.toFloat())
            .putString("pattern", s.pattern).putString("job", s.job).putString("prefix", s.prefix)
            .putBoolean("autoShow", s.autoShow).putBoolean("keepScreenOn", s.keepScreenOn)
            .putBoolean("paneOpen", s.paneOpen)
            .putString("saveTo", s.saveTo).putBoolean("lcdReview", s.lcdReview).putFloat("lcdHoldSec", s.lcdHoldSec.toFloat())
            .putString("memoryPrefix", s.memoryPrefix).putInt("memoryCounter", s.memoryCounter)
            .putBoolean("cameraAutoConnect", s.cameraAutoConnect).putBoolean("cameraPaneOpen", s.cameraPaneOpen)
            .putString("quick", JSONArray(s.quick).toString())
            .putString("paneTab", s.paneTab).putBoolean("volumeShutter", s.volumeShutter)
            .putBoolean("lvGrid", s.lvGrid).putBoolean("lvAfOnTap", s.lvAfOnTap)
            .putString("bracketParam", s.bracketParam).putInt("bracketShots", s.bracketShots)
            .putFloat("bracketStep", s.bracketStep.toFloat()).putString("bracketOrder", s.bracketOrder)
            .apply()
    }

    fun resetAll() {
        sp.edit().clear().apply()
        _flow.value = Settings()
    }
}
