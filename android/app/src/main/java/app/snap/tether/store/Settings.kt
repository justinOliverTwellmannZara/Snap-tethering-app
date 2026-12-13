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
)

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
        )
    }

    fun update(change: (Settings) -> Settings) {
        val s = change(_flow.value).let {
            it.copy(
                pollSec = it.pollSec.coerceIn(0.1, 5.0),
                retrySec = it.retrySec.coerceIn(1.0, 15.0),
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
            .apply()
    }

    fun resetAll() {
        sp.edit().clear().apply()
        _flow.value = Settings()
    }
}
