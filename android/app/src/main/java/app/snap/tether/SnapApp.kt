package app.snap.tether

import android.app.Application
import android.content.Context
import app.snap.tether.store.SessionStore
import app.snap.tether.store.SettingsStore
import app.snap.tether.ui.Images
import app.snap.tether.wireless.Wireless
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

/** One of each for the whole app (they outlive screen rotations). */
class SnapApp : Application() {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    lateinit var settings: SettingsStore
    lateinit var store: SessionStore
    lateinit var wireless: Wireless
    lateinit var images: Images

    override fun onCreate() {
        super.onCreate()
        settings = SettingsStore(this)
        store = SessionStore(this, settings)
        wireless = Wireless(this, settings, store, scope)
        images = Images(this)
    }
}

object BuildConfigInfo {
    fun version(ctx: Context): String = runCatching {
        ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName
    }.getOrNull() ?: "?"
}
