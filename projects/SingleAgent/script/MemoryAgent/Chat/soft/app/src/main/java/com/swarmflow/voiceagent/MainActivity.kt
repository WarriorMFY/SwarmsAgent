package com.swarmflow.voiceagent

import android.content.Intent
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.ui.Modifier
import androidx.lifecycle.ViewModelProvider
import com.swarmflow.voiceagent.core.AgentLoop
import com.swarmflow.voiceagent.ui.VoiceScreen
import com.swarmflow.voiceagent.voice.MicProbe
import java.io.File

class MainActivity : ComponentActivity() {

    private lateinit var loop: AgentLoop

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // 仅前台可用：靠常亮屏幕保证对话期间不被锁屏打断，不申请前台服务
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        loop = ViewModelProvider(this)[AgentLoop::class.java]
        handleIntent(intent)

        setContent {
            MaterialTheme(
                colorScheme = if (isSystemInDarkTheme()) darkColorScheme() else lightColorScheme()
            ) {
                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color = MaterialTheme.colorScheme.background,
                ) {
                    VoiceScreen(loop = loop)
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    /** debug 包才处理：把 intent 里的文字当作"用户说的话"，用于无语音识别的环境自测。 */
    private fun handleIntent(intent: Intent?) {
        if (!BuildConfig.DEBUG) return
        val say = intent?.getStringExtra(EXTRA_SAY)?.trim()
        if (!say.isNullOrEmpty()) loop.debugSay(say)
        // 把一段 WAV 当作"用户说的话"，跳过麦克风直接验识别
        val wav = intent?.getStringExtra(EXTRA_WAV)
        if (!wav.isNullOrEmpty()) loop.debugListen(File(wav))
        // 只验播报：不经过 LLM，直接念一句；配合 EXTRA_VOICE 逐个验听音色
        val voice = intent?.getStringExtra(EXTRA_VOICE)?.trim()?.toIntOrNull()
        if (voice != null) loop.debugSetVoice(voice)
        val speak = intent?.getStringExtra(EXTRA_SPEAK)?.trim()
        if (!speak.isNullOrEmpty()) loop.debugSpeak(speak)
        // 麦克风电平探针：确认宿主麦克风的声音真的进了虚拟机
        if (intent?.getStringExtra(EXTRA_PROBE) == "mic") MicProbe.run()
        // 导出多个音色的 wav 样本，用来事后挑人声
        val dump = intent?.getStringExtra(EXTRA_DUMP)?.trim()
        if (!dump.isNullOrEmpty()) loop.debugDumpVoices(dump, 2)
    }

    private companion object {
        const val EXTRA_SAY = "say"
        const val EXTRA_WAV = "wav"
        const val EXTRA_SPEAK = "speak"
        const val EXTRA_VOICE = "voice"
        const val EXTRA_PROBE = "probe"
        const val EXTRA_DUMP = "dump"
    }
}
