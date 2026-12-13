package app.snap.tether

import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import app.snap.tether.ui.MainScreen
import app.snap.tether.ui.SnapTheme
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, false)     // the screens keep clear of the bars themselves
        val app = application as SnapApp
        // test / setup hook: adb shell am start -n app.snap.tether/.MainActivity --es connect 10.0.2.2:8000
        intent?.getStringExtra("connect")?.let { app.wireless.connect(it) } ?: app.wireless.autoConnect()
        lifecycleScope.launch { app.store.dropMissing() }
        setContent {
            SnapTheme {
                val s by app.settings.flow.collectAsState()
                LaunchedEffect(s.keepScreenOn) {
                    if (s.keepScreenOn) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                    else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                }
                MainScreen(app, onFullScreen = { full -> fullScreen(full) })
            }
        }
    }

    private fun fullScreen(on: Boolean) {
        val c = WindowCompat.getInsetsController(window, window.decorView)
        if (on) {
            c.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            c.hide(WindowInsetsCompat.Type.systemBars())
        } else {
            c.show(WindowInsetsCompat.Type.systemBars())
        }
    }
}
