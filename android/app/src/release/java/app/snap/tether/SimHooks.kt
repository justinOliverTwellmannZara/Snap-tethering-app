package app.snap.tether

import android.content.Intent

/** Test hooks exist only in debug builds. */
object SimHooks {
    @Suppress("UNUSED_PARAMETER")
    fun apply(app: SnapApp, intent: Intent?) {}
}
