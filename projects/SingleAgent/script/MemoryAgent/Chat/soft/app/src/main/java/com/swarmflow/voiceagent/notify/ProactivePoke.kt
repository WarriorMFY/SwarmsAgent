package com.swarmflow.voiceagent.notify

import android.content.Context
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
import java.time.LocalDate
import java.time.LocalDateTime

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
        // 闹钟和轮询会同时来敲门，这里统一把关：今天已经处理过、或者已经过了宽限窗，都不再问模型
        if (!force) {
            val today = LocalDate.now()
            if (PokeStore(app).lastDay() == today) {
                Log.i(TAG, "poke 跳过：今天已经处理过")
                return Result.Skipped
            }
            val due = ProactivePlan.due()
            if (due == null || Duration.between(due, LocalDateTime.now()) > ProactivePlan.GRACE) {
                Log.i(TAG, "poke 跳过：不在时间窗内（最近时点 $due）")
                return Result.Skipped
            }
        }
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
                    return attemptOnce(app, quiet)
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

    private suspend fun attemptOnce(app: Context, quiet: Boolean): Result {
        val store = SettingsStore(app)
        val pokeStore = PokeStore(app)
        val memory = MemoryBackends.create(MemoryModeStore(app).load(), File(app.filesDir, "agent"))

        val payload = withContext(Dispatchers.IO) { memory.payload() }
        // 严格版整份 memory.md 当 system；窗口版走摘要 + 窗口，两条路只差一个通道后缀
        val suffix = buildString {
            append(AgentPrompt.PROACTIVE_SUFFIX)
            if (pokeStore.lastDay() == LocalDate.now() && pokeStore.lastText().isNotBlank()) {
                append("\n\n")
                append(AgentPrompt.proactiveRepeatHint(pokeStore.lastText()))
            }
        }
        val llm = LlmClient { store.value }
        val system = payload.system?.let { it + "\n\n" + suffix }
        val reply = system?.let { llm.streamWithSystem(it, AgentPrompt.PROACTIVE_ASK) }
            ?: llm.stream(payload.turns, payload.summary, AgentPrompt.PROACTIVE_ASK, suffix)

        val buffer = StringBuilder()
        reply.collect { buffer.append(it) }
        val text = Sanitizer.display(buffer.toString()).trim()

        if (isSilent(text)) {
            // 没有值得提的事：不落盘、不响铃，但今天算处理过了
            pokeStore.markDay(LocalDate.now())
            Log.i(TAG, "poke 静默：模型没有找到值得提醒的事（$text）")
            return Result.Silent
        }

        withContext(Dispatchers.IO) {
            // 只写助手这一行：user 那半句是代码编的，写进去会污染记忆
            memory.append("assistant", text)
        }
        pokeStore.markSent(LocalDate.now(), text)
        ProactiveNotifier.post(app, text, fullScreen = !quiet)
        // 声音自己播：渠道那一声在这台机器上没响过，而我们至少能把它记进日志
        Chime.play(app)
        Log.i(TAG, "poke 已发送：$text")
        return Result.Sent(text)
    }

    /** 模型输出“无”就是主动沉默；容错一下标点和空串。 */
    private fun isSilent(text: String): Boolean {
        val core = text.trim().trimEnd('。', '.', '！', '!', '～', '~', '，', ',')
        return core.isEmpty() || core == "无" || core == "没有"
    }

    private const val TAG = "ProactivePoke"
}
