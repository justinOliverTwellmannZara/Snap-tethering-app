package app.snap.tether.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.material3.Icon
import android.view.inputmethod.InputMethodManager
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.LocalView

object C {
    val bg = Color(0xFF1E1F23)
    val panel = Color(0xFF26282D)
    val raised = Color(0xFF30333A)
    val border = Color(0xFF3A3D44)
    val text = Color(0xFFE8E8EA)
    val dim = Color(0xFF9A9CA3)
    val accent = Color(0xFF4FA3F7)
    val ready = Color(0xFF3DBE6B)
    val warn = Color(0xFFE8A23A)
    val error = Color(0xFFE5534B)
    val star = Color(0xFFF5C542)

    fun forState(s: String) = when (s) {
        "connected" -> ready
        "connecting", "waiting" -> warn
        "error" -> error
        else -> dim
    }
}

/** Finger size: nothing tappable smaller than this. */
val TOUCH = 56.dp

@Composable
fun SnapTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = C.accent, onPrimary = Color.White, background = C.bg, surface = C.panel,
            onSurface = C.text, onBackground = C.text, surfaceVariant = C.raised, outline = C.border,
            secondary = C.accent, error = C.error,
        ),
        content = content,
    )
}

@Composable
fun Dot(color: Color, size: Int = 14) {
    Box(Modifier.size(size.dp).background(color, CircleShape))
}

@Composable
fun BigButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    primary: Boolean = false,
    danger: Boolean = false,
    enabled: Boolean = true,
    icon: ImageVector? = null,
) {
    val shape = RoundedCornerShape(10.dp)
    val content: @Composable () -> Unit = {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center) {
            if (icon != null) {
                Icon(icon, contentDescription = null, modifier = Modifier.size(24.dp))
                Spacer(Modifier.width(10.dp))
            }
            Text(text, fontSize = 17.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
        }
    }
    if (primary || danger) {
        Button(
            onClick = onClick, enabled = enabled, shape = shape,
            colors = ButtonDefaults.buttonColors(containerColor = if (danger) C.error else C.accent, contentColor = Color.White),
            contentPadding = PaddingValues(horizontal = 20.dp),
            modifier = modifier.defaultMinSize(minHeight = TOUCH),
        ) { content() }
    } else {
        OutlinedButton(
            onClick = onClick, enabled = enabled, shape = shape,
            border = BorderStroke(1.dp, C.border),
            colors = ButtonDefaults.outlinedButtonColors(containerColor = C.raised, contentColor = C.text),
            contentPadding = PaddingValues(horizontal = 20.dp),
            modifier = modifier.defaultMinSize(minHeight = TOUCH),
        ) { content() }
    }
}

@Composable
fun SectionTitle(text: String, modifier: Modifier = Modifier) {
    Text(text.uppercase(), color = C.dim, fontSize = 13.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.sp,
        modifier = modifier.padding(top = 18.dp, bottom = 8.dp))
}

/** Puts the on-screen keyboard away: Compose's way, plus Android's own (Android 11 needs both). */
@Composable
fun rememberHideKeyboard(): () -> Unit {
    val view = LocalView.current
    val kc = LocalSoftwareKeyboardController.current
    val fm = LocalFocusManager.current
    return remember(view, kc, fm) {
        {
            kc?.hide()
            fm.clearFocus(force = true)
            view.context.getSystemService(InputMethodManager::class.java)?.hideSoftInputFromWindow(view.windowToken, 0)
        }
    }
}
