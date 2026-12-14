package com.swarmflow.voiceagent.notify

import android.content.Context
import android.os.Build
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import com.swarmflow.voiceagent.core.ProactivePlan
import com.swarmflow.voiceagent.data.AgentPrompt
import com.swarmflow.voiceagent.data.PokeStore
import com.swarmflow.voiceagent.data.SettingsStore
import com.swarmflow.voiceagent.llm.LlmClient
import com.swarmflow.voiceagent.memory.MemoryBackends
import com.swarmflow.voiceagent.memory.MemoryModeStore
import com.swarmflow.voiceagent.voice.Chime
import com.swarmflow.voiceagent.voice.Sanitizer
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import java.io.File
import java.time.Duration
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.format.DateTimeFormatter

/**
 * 一条主动提醒的完整事务：读记忆 → 问模型 → 落盘 → 记打卡 → 发通知 + 提示音。
 *
 * 为什么不放在 AgentLoop 里：锁屏深睡后进程会被系统冻结，唯一能穿透的是 AlarmManager，
 * 而闹钟触发时可能连 Activity 都没有。所以这里不碰任何界面状态，
 * 界面那一层只负责把 [Result] 画成气泡和红点。
 *
 * 刚被闹钟唤醒的那几秒网络常常还没就绪，所以内部自带两次短退避重试。
 */
object ProactivePoke {

    sealed interface Result {
        /** 真的发了一条。 */
        data class Sent(val text: String) : Result

        /** 模型判断今天没有值得提的事。 */
        data object Silent : Result

        /** 连试三次都失败（多半是刚唤醒、断网）。 */
        data class Failed(val error: Throwable?) : Result

        /** 开关关着 / 没填 Key / 上一次还没跑完。 */
        data object Skipped : Result
    }

    /** 同一时刻只允许一个 poke 在跑：闹钟和轮询不能各发一条。 */
    @Volatile
    private var running = false

    /** 三次尝试之间的等待：唤醒后网络通常几秒内就能用。 */
    private val RETRY_DELAYS_MS = longArrayOf(8_000L, 15_000L)

    @Volatile
    var lastError: Throwable? = null
        private set

    /**
     * @param force 仅 debug 入口用：绕过「重要事宜提醒」开关，单独验内容质量。
     * @param quiet 应用就在前台（界面自己会画气泡）：不盖屏弹卡片，但通知和提示音照旧。
     */
    suspend fun poke(context: Context, force: Boolean = false, quiet: Boolean = false): Result {
        val app = context.applicationContext
        val settings = SettingsStore(app).value
        if (!force && !settings.proactiveEnabled) {
            Log.i(TAG, "poke 跳过：开关关闭")
            return Result.Skipped
        }
        if (!settings.isReady) {
            Log.i(TAG, "poke 跳过：还没填 API Key")
            return Result.Skipped
        }
        if (running) {
            Log.i(TAG, "poke 跳过：上一次还没跑完")
            return Result.Skipped
        }
        // 闹钟和轮询会同时来敲门，这里统一把关：不在宽限窗内、或者这个插槽已经处理过，都不再问模型
        val now = LocalDateTime.now()
        val due = ProactivePlan.due(now)
        if (!force) {
            if (due == null || Duration.between(due, now) > ProactivePlan.GRACE) {
                Log.i(TAG, "poke 跳过：不在时间窗内（最近插槽 $due）")
                return Result.Skipped
            }
            if (PokeStore(app).lastSlot() == due.toString()) {
                Log.i(TAG, "poke 跳过：这个插槽已经处理过（$due）")
                return Result.Skipped
            }
        }
        // 这次触发的身份：落在哪个插槽上就算哪个，force 也照算。
        // 否则调试入口会把“当下时间”写进打卡，轮询发现插槽对不上，会紧接着再问一遍模型。
        val slot = due ?: now
        running = true
        try {
            var last: Throwable? = null
            for (attempt in 0..RETRY_DELAYS_MS.size) {
                if (attempt > 0) {
                    val wait = RETRY_DELAYS_MS[attempt - 1]
                    Log.i(TAG, "poke 第 ${attempt + 1} 次尝试：${wait / 1000} 秒后")
                    delay(wait)
                }
                try {
                    return attemptOnce(app, quiet, persist = !force, slot = slot)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    last = e
                    lastError = e
                    Log.w(TAG, "poke 第 ${attempt + 1} 次失败", e)
                }
            }
            return Result.Failed(last)
        } finally {
            running = false
        }
    }

    private suspend fun attemptOnce(app: Context, quiet: Boolean, persist: Boolean, slot: LocalDateTime): Result {
        val store = SettingsStore(app)
        val pokeStore = PokeStore(app)
        val memory = MemoryBackends.create(MemoryModeStore(app).load(), File(app.filesDir, "agent"))

        val payload = withContext(Dispatchers.IO) { memory.payload() }
        // 只拼两样：场景提示词 + memory.md，不加任何“今天已说过什么”的附加提示
        val suffix = AgentPrompt.proactiveSuffix(LocalTime.now().format(CLOCK))
        val llm = LlmClient { store.value }
        val system = payload.system?.let { it + "\n\n" + suffix }
        val reply = system?.let { llm.streamWithSystem(it, AgentPrompt.PROACTIVE_ASK, POKE_TEMPERATURE) }
            ?: llm.stream(payload.turns, payload.summary, AgentPrompt.PROACTIVE_ASK, suffix)

        val buffer = StringBuilder()
        reply.collect { buffer.append(it) }
        val text = Sanitizer.display(buffer.toString()).trim()

        if (isSilent(text)) {
            // 没有值得提的事：不落盘、不响铃，但这个插槽算处理过了（下个整点照常问）
            pokeStore.markHandled(slot)
            Log.i(TAG, "poke 静默：模型没有找到值得提醒的事（$text）")
            return Result.Silent
        }

        // 调试入口（force）发的是测试消息，一律不落盘：真机上的 memory.md 是用户真实记忆，
        // 不能被“测试提醒”混进去。正常到点触发照旧写一条，模型才知道自己刚才说过什么。
        if (persist) {
            withContext(Dispatchers.IO) {
                // 只写助手这一行：user 那半句是代码编的，写进去会污染记忆
                memory.append("assistant", text)
            }
        }
        pokeStore.markHandled(slot)
        // 到这里才算“真的要发”：点屏、震动都放在这一行之后，静默时一律不碰。
        // 有全屏权限时不自己点屏——屏先亮会让系统把全屏意图降成一条横幅，卡片反而更晚。
        if (!ProactiveNotifier.canFullScreen(app)) wakeScreen(app)
        haptic(app)
        ProactiveNotifier.post(app, text, fullScreen = !quiet)
        // 声音自己播：渠道那一声在这台机器上没响过，而我们至少能把它记进日志
        Chime.play(app)
        Log.i(TAG, "poke 已发送：$text")
        return Result.Sent(text)
    }

    /**
     * 模型回“静默”就是这一刻不该打扰。
     *
     * 主判是哨兵 token：提示词要求无需提醒时只回【静默】，带方括号模型很难把它当正文，
     * 即使模型不听话把它塞进一句解释里（“……其实这会没要提醒的，【静默】”），contains 也能兜住。
     * 同时保留旧的“静默/无/没有”精确匹配与空串，以免模型回到老习惯时漏判；首尾中文引号一并去掉。
     */
    private fun isSilent(text: String): Boolean {
        if (text.contains("【静默】")) return true
        val core = text.trim().trimEnd('。', '.', '！', '!', '～', '~', '，', ',', '“', '”', '"')
        return core.isEmpty() || core == "静默" || core == "无" || core == "没有"
    }

    /**
     * 震两短一长。
     *
     * 放在这里而不是 Receiver 里，是因为要等模型答复：逻辑上静默的那一刻，
     * 用户不应该有任何感觉（震动、亮屏都算）。
     */
    internal fun haptic(context: Context) {
        runCatching {
            val vibrator = if (Build.VERSION.SDK_INT >= 31) {
                context.getSystemService(VibratorManager::class.java)?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                context.getSystemService(Vibrator::class.java)
            } ?: return
            if (!vibrator.hasVibrator()) return
            if (Build.VERSION.SDK_INT >= 26) {
                vibrator.vibrate(VibrationEffect.createWaveform(VIBRATE_PATTERN, -1))
            } else {
                @Suppress("DEPRECATION")
                vibrator.vibrate(VIBRATE_PATTERN, -1)
            }
            Log.i(TAG, "震动：两短一长")
        }.onFailure { Log.w(TAG, "震动失败", it) }
    }

    /**
     * 没拿到全屏通知权限时的兜底：自己点亮屏幕，至少让横幅刷得出来。
     *
     * 有全屏权限时**不点**：屏先亮会让系统把全屏意图降成一条横幅，卡片反而更晚，
     * 而 MIUI 还会把横幅藏起来。
     */
    @Suppress("DEPRECATION")
    internal fun wakeScreen(context: Context) {
        runCatching {
            context.getSystemService(PowerManager::class.java)
                ?.newWakeLock(
                    PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
                    "voiceagent:poke:screen",
                )
                // 只是把屏幕点亮给人看，等系统自己的点亮计时接管
                ?.apply { acquire(SCREEN_WAKE_MS) }
            Log.i(TAG, "点亮屏幕：已请求")
        }.onFailure { Log.w(TAG, "点亮屏幕失败", it) }
    }

    /** 场景提示词里填的“当前时间”：用真实时间，不用插槽时间。 */
    private val CLOCK = DateTimeFormatter.ofPattern("HH:mm")

    /**
     * poke 问模型时的采样温度：压到接近确定性，让“没得提醒就只回静默”更常被遵守，
     * 降低模型把“静默”夹进一长句解释里、从而误发通知的概率。打字/语音通道仍是 0.6。
     */
    private const val POKE_TEMPERATURE = 0.1

    /** 两短一长：和系统默认通知的节奏差不多，不吓人。 */
    private val VIBRATE_PATTERN = longArrayOf(0L, 180L, 140L, 180L, 140L, 400L)

    /** 点屏后亮多久：够看清锁屏上的横幅就行，剩下的交给系统自己的亮屏计时。 */
    private const val SCREEN_WAKE_MS = 5_000L

    private const val TAG = "ProactivePoke"
}
