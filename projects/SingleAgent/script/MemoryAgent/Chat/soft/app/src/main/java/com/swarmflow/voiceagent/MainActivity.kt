package com.swarmflow.voiceagent

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.swarmflow.voiceagent.core.AgentLoop
import com.swarmflow.voiceagent.memory.MemoryMode
import com.swarmflow.voiceagent.notify.ProactiveAlarm
import com.swarmflow.voiceagent.ui.ChatScreen
import com.swarmflow.voiceagent.ui.SettingsSheet
import com.swarmflow.voiceagent.ui.VoiceScreen
import com.swarmflow.voiceagent.voice.MicProbe
import java.io.File
import java.time.LocalDateTime

class MainActivity : ComponentActivity() {

    private lateinit var loop: AgentLoop

    /** 通知权限：Android 13+ 才能弹通知，没拿到就安静降级成「只有红点」。 */
    private val notificationPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    private fun ensureNotificationPermission() {
        if (Build.VERSION.SDK_INT < 33) return
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) return
        notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // 仅前台可用：靠常亮屏幕保证对话期间不被锁屏打断，不申请前台服务
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        loop = ViewModelProvider(this)[AgentLoop::class.java]
        handleIntent(intent)
        // 开关是开着的，就确保能弹通知（只在第一次或拒绝后还会问一次）
        if (loop.settings.value.proactiveEnabled) ensureNotificationPermission()

        setContent {
            MaterialTheme(
                colorScheme = if (isSystemInDarkTheme()) ForestBeigeDark else ForestBeigeLight
            ) {
                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color = MaterialTheme.colorScheme.background,
                ) {
                    val memoryBytes by loop.memoryBytes.collectAsStateWithLifecycle()
                    val unread by loop.unread.collectAsStateWithLifecycle()
                    val settings by loop.settings.collectAsStateWithLifecycle()
                    val openChat by loop.openChat.collectAsStateWithLifecycle()
                    var chatMode by remember { mutableStateOf(false) }
                    var showSettings by remember { mutableStateOf(false) }

                    // 点通知进来：直接落到打字页，不用用户自己滑
                    LaunchedEffect(openChat) {
                        if (openChat) {
                            chatMode = true
                            loop.consumeOpenChat()
                        }
                    }

                    Column(
                        modifier = Modifier
                            .fillMaxSize()
                            .safeDrawingPadding()
                    ) {
                        // 固定顶部栏：记忆用量 + 设置，切换交互方式时它不动
                        AppTopBar(
                            memoryBytes = memoryBytes,
                            unread = unread,
                            onSettings = { showSettings = true },
                        )
                        // 只有这一块随语音/打字切换，滑动也只在这里生效
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxWidth()
                        ) {
                            if (chatMode) {
                                ChatScreen(loop = loop, onBack = { chatMode = false })
                            } else {
                                VoiceScreen(loop = loop, onOpenChat = { chatMode = true })
                            }
                        }
                    }

                    if (showSettings) {
                        SettingsSheet(
                            initial = settings,
                            encrypted = loop.isKeyEncrypted(),
                            voiceCount = loop.voiceCount,
                            onDismiss = { showSettings = false },
                            // 试听只推给引擎，不落盘；用户真选了再点保存
                            onPreview = { loop.previewVoice(it) },
                            onSave = {
                                loop.updateSettings(it)
                                if (it.proactiveEnabled) ensureNotificationPermission()
                                showSettings = false
                            },
                        )
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        // 前台兜底自愈：只要回到前台就重排一次闹钟链。
        // 应用被杀、重启、或那条唯一闹钟被系统单独丢掉时，链就断了；
        // 光靠 ViewModel 初始化（只在冷启动跑）和改设置才重排，不够。
        // 调试闹钟用的是独立请求码（REQUEST_CODE_DEBUG），不会被这里覆盖。
        if (::loop.isInitialized && loop.settings.value.proactiveEnabled) {
            ProactiveAlarm.scheduleNext(this)
        }
    }

    /** 通知点进来要落到打字页：这条正式包也要生效，所以放在 debug 判断之前。 */
    private fun handleIntent(intent: Intent?) {
        if (intent?.getBooleanExtra(EXTRA_OPEN_CHAT, false) == true) loop.requestOpenChat()
        // 下面全部是 debug 包才处理的：把 intent 里的文字当作「用户说的话」，用于无语音识别的环境自测。
        if (!BuildConfig.DEBUG) return
        // 切换记忆实现：--es memory strict|window（严格版 = memory.md 全量，窗口版 = 原实现）
        val memoryMode = intent?.getStringExtra(EXTRA_MEMORY)?.trim()
        if (!memoryMode.isNullOrEmpty()) loop.setMemoryMode(MemoryMode.of(memoryMode))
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
        // 主动提醒：--es proactive on|off 控开关，--es poke now|force 立刻跑一次（不等整点）
        val proactive = intent?.getStringExtra(EXTRA_PROACTIVE)?.trim()
        if (!proactive.isNullOrEmpty()) loop.debugProactive(proactive.equals("on", ignoreCase = true))
        val poke = intent?.getStringExtra(EXTRA_POKE)?.trim()
        if (!poke.isNullOrEmpty()) loop.debugPoke(force = poke.equals("force", ignoreCase = true))
        if (intent?.getStringExtra(EXTRA_CHIME) != null) loop.debugChime()
        // 闹钟真机验证：--es alarm 60 → 60 秒后由系统闹钟跑一次，用来验「锁屏能不能收到」
        // 配上 --es alarmText "…" 就跳过模型直接发这句，用来单独验锁屏的亮屏/响声/卡片
        val alarm = intent?.getStringExtra(EXTRA_ALARM)?.trim()?.toLongOrNull()
        if (alarm != null) {
            ProactiveAlarm.scheduleAt(
                this,
                LocalDateTime.now().plusSeconds(alarm),
                force = true,
                debugText = intent.getStringExtra(EXTRA_ALARM_TEXT),
                requestCode = ProactiveAlarm.REQUEST_CODE_DEBUG,
            )
            Log.i("MainActivity", "调试闹钟：$alarm 秒后")
        }
    }

    // 公开是为了给 ProactiveNotifier 拼通知的跳转 intent
    companion object {
        const val EXTRA_OPEN_CHAT = "openChat"
        const val EXTRA_SAY = "say"
        const val EXTRA_MEMORY = "memory"
        const val EXTRA_WAV = "wav"
        const val EXTRA_SPEAK = "speak"
        const val EXTRA_VOICE = "voice"
        const val EXTRA_PROBE = "probe"
        const val EXTRA_DUMP = "dump"
        const val EXTRA_POKE = "poke"
        const val EXTRA_PROACTIVE = "proactive"
        const val EXTRA_CHIME = "chime"
        const val EXTRA_ALARM = "alarm"
        const val EXTRA_ALARM_TEXT = "alarmText"
    }
}

/**
 * 固定顶部栏：左边记忆用量、右边未读红点 + 设置。
 * 语音/打字切换只发生在它下方，所以这一条永远不动。
 */
@Composable
private fun AppTopBar(memoryBytes: Long, unread: Int, onSettings: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(start = 12.dp, end = 4.dp, top = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        MemoryUsage(bytes = memoryBytes)
        Spacer(Modifier.weight(1f))
        if (unread > 0) {
            // 主动消息到了但人不在打字页：一颗小红点，不自动跳页
            Surface(
                color = MaterialTheme.colorScheme.error,
                shape = CircleShape,
                modifier = Modifier.size(8.dp),
            ) {}
            Spacer(Modifier.width(6.dp))
        }
        IconButton(onClick = onSettings) {
            Icon(
                imageVector = Icons.Filled.Settings,
                contentDescription = "设置",
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/**
 * 记忆用量：一颗大脑 + 百分比。
 *
 * 严格模式下 memory.md 只增不减，200KB 作为软上限（约 6.8 万字），
 * 超过 80% 百分比变橙、满格变红。
 */
@Composable
private fun MemoryUsage(bytes: Long) {
    val ratio = (bytes.toFloat() / MEMORY_SOFT_LIMIT_BYTES).coerceIn(0f, 1f)
    val color = when {
        ratio >= 1f -> MaterialTheme.colorScheme.error
        ratio >= 0.8f -> Color(0xFFEF6C00)
        else -> MaterialTheme.colorScheme.primary
    }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(text = "\uD83E\uDDE0", fontSize = 14.sp)
        Spacer(Modifier.width(5.dp))
        Text(
            text = "${Math.round(ratio * 100)}%",
            style = MaterialTheme.typography.labelSmall,
            color = color,
        )
    }
}

/** 记忆用量软上限（字节）。严格模式不会自动压缩，超过就只能靠用户手动清理。 */
private const val MEMORY_SOFT_LIMIT_BYTES = 200 * 1024

/**
 * 森林米色：深一点的森林绿 + 米色纸感背景，安静陪伴的调子。
 * 只改前端观感，不涉及任何业务逻辑。
 */
private val ForestBeigeLight = lightColorScheme(
    primary = Color(0xFF5F7F4A),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFFDCE5CF),
    onPrimaryContainer = Color(0xFF1B2813),
    secondary = Color(0xFF7C8A69),
    onSecondary = Color(0xFFFFFFFF),
    secondaryContainer = Color(0xFFE7E6D6),
    onSecondaryContainer = Color(0xFF1E2118),
    background = Color(0xFFF8F5EC),
    onBackground = Color(0xFF1C1C17),
    surface = Color(0xFFF8F5EC),
    onSurface = Color(0xFF1C1C17),
    surfaceVariant = Color(0xFFE7E3D4),
    onSurfaceVariant = Color(0xFF4A4A3E),
    outline = Color(0xFF7B7B6A),
    error = Color(0xFFBA1A1A),
    onError = Color(0xFFFFFFFF),
)

private val ForestBeigeDark = darkColorScheme(
    primary = Color(0xFFB6CFA0),
    onPrimary = Color(0xFF223415),
    primaryContainer = Color(0xFF3E5529),
    onPrimaryContainer = Color(0xFFDCE5CF),
    background = Color(0xFF14150F),
    onBackground = Color(0xFFE6E4DA),
    surface = Color(0xFF14150F),
    onSurface = Color(0xFFE6E4DA),
    surfaceVariant = Color(0xFF454839),
    onSurfaceVariant = Color(0xFFC6C8B8),
)
