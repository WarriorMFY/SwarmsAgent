package com.swarmflow.voiceagent.notify

import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay

/**
 * 提醒到点时的全屏界面，走通知的 full-screen intent 拉起。
 *
 * 为什么要有这一屏：只发通知的话，锁屏上到底显示不显示由 ROM 说了算——
 * 实测这台机器连系统自己发的通知都不给显示在锁屏上。全屏界面是应用自己画的，
 * 盖在锁屏之上（banner 样式），屏幕会亮、内容一定看得见，且**不需要解锁**。
 *
 * 声音不在这里播：提示音由闹钟那条链路统一播（[com.swarmflow.voiceagent.voice.Chime]），
 * 这里再播一次就是两声。
 */
class PokeAlertActivity : ComponentActivity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // 锁屏之上显示、并把屏幕点亮；minSdk 26 上只能走废弃的 window flag
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(
                WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                    WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON,
            )
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        val text = intent?.getStringExtra(EXTRA_TEXT).orEmpty()
        setContent {
            MaterialTheme(colorScheme = AlertColors) {
                AlertCard(text = text, onAcknowledge = ::acknowledge, onTimeout = ::finish)
            }
        }
    }

    private fun acknowledge() {
        // 人已经看见了：通知也收掉，别在通知栏留一条陈旧的
        ProactiveNotifier.cancel(this)
        finish()
    }

    @Composable
    private fun AlertCard(text: String, onAcknowledge: () -> Unit, onTimeout: () -> Unit) {
        // 放久了自己收：用户不在跟前时不要让这屏一直亮着。
        // 但通知要留着——他解锁后应该还能在通知栏看到是哪件事。
        LaunchedEffect(Unit) {
            delay(AUTO_DISMISS_MS)
            onTimeout()
        }
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(Color(0x99000000))
                .padding(24.dp),
            contentAlignment = Alignment.Center,
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(Color(0xFFF8F5EC), RoundedCornerShape(20.dp))
                    .padding(24.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                Text(
                    text = "重要事宜提醒",
                    color = Color(0xFF5F7F4A),
                    fontSize = 15.sp,
                    fontWeight = FontWeight.Medium,
                )
                Text(
                    text = text,
                    color = Color(0xFF1E2118),
                    fontSize = 20.sp,
                    lineHeight = 30.sp,
                )
                Button(
                    onClick = onAcknowledge,
                    modifier = Modifier.fillMaxWidth(),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = Color(0xFF5F7F4A),
                        contentColor = Color.White,
                    ),
                ) {
                    Text("知道了")
                }
            }
        }
    }

    companion object {
        const val EXTRA_TEXT = "alert_text"
        /** 亮屏十几秒够看清了；再长就变成“手机自己亮着”，费电也扎眼。 */
        private const val AUTO_DISMISS_MS = 15_000L
        private val AlertColors = lightColorScheme(
            background = Color(0xFFF8F5EC),
            surface = Color(0xFFF8F5EC),
        )
    }
}
