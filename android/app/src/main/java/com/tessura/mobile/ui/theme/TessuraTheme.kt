package com.tessura.mobile.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

// Clean, flat, matte neutral palette — ZERO neon, ZERO glow, ZERO gradient clutter
val ZincBackground = Color(0xFF111315)
val ZincSurface = Color(0xFF181B1F)
val ZincSurfaceVariant = Color(0xFF20242A)
val ZincBorder = Color(0xFF2A2F36)
val TextPrimary = Color(0xFFECEFF4)
val TextSecondary = Color(0xFF949BA4)
val FlatBlue = Color(0xFF2563EB)
val FlatRed = Color(0xFFDC2626)
val FlatGreen = Color(0xFF16A34A)
val FlatAmber = Color(0xFFD97706)

private val TessuraColorScheme = darkColorScheme(
    primary = FlatBlue,
    onPrimary = Color.White,
    background = ZincBackground,
    onBackground = TextPrimary,
    surface = ZincSurface,
    onSurface = TextPrimary,
    surfaceVariant = ZincSurfaceVariant,
    onSurfaceVariant = TextSecondary,
    outline = ZincBorder,
    error = FlatRed,
    onError = Color.White
)

@Composable
fun TessuraTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = TessuraColorScheme,
        content = content
    )
}
