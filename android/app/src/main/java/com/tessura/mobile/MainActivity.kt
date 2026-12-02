package com.tessura.mobile

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.lifecycle.viewmodel.compose.viewModel
import com.tessura.mobile.ui.TessuraMainScreen
import com.tessura.mobile.ui.TessuraViewModel
import com.tessura.mobile.ui.theme.TessuraTheme

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val sharedText = if (intent?.action == Intent.ACTION_SEND && intent.type == "text/plain") {
            intent.getStringExtra(Intent.EXTRA_TEXT)
        } else {
            null
        }

        setContent {
            TessuraTheme {
                val vm: TessuraViewModel = viewModel()
                TessuraMainScreen(
                    viewModel = vm,
                    initialSharedUrl = sharedText
                )
            }
        }
    }
}
