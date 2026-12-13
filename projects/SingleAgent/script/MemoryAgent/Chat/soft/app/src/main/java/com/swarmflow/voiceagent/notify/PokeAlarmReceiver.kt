package com.swarmflow.voiceagent.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.PowerManager
import android.util.Log
import com.swarmflow.voiceagent.BuildConfig
import com.swarmflow.voiceagent.voice.Chime
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout

/**
 * 系统闹钟到点的落地点。
 *
 * 深睡里被唤醒时进程可能没有 Activity、也可能刚被解冻，所以这里：
 * 1. 拿一把 120 秒的短唤醒锁，保证 LLM 请求期间 CPU 不睡回去；
 * 2. 用 [BroadcastReceiver.goAsync] 把窗口撑开；
 * 3. 跑完无论成败都排下一次（失败则 10 分钟后再来一次）。
 */
class PokeAlarmReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext
        val pending = goAsync()
        val wakeLock = runCatching {
            context.getSystemService(PowerManager::class.java)
                ?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, WAKE_LOCK_TAG)
                ?.apply { acquire(WAKE_LOCK_TIMEOUT_MS) }
        }.getOrNull()

        Log.i(TAG, "闹钟到点")
        val force = intent.getBooleanExtra(ProactiveAlarm.EXTRA_FORCE, false)
        // 点屏与震动一律留到“确认真的要发”那一刻（[ProactivePoke] 里）再做：
        // 模型可能回静默，那就一点动静都不能有，否则深夜也会把人吓醒。
        val canFullScreen = ProactiveNotifier.canFullScreen(app)
        Log.i(TAG, "全屏通知权限：$canFullScreen")
        val debugText = intent.getStringExtra(ProactiveAlarm.EXTRA_DEBUG_TEXT)
        Thread {
            var retried = false
            try {
                // 调试：跳过模型，直接走「通知 + 提示音」——只为了单独验锁屏那一段
                if (BuildConfig.DEBUG && !debugText.isNullOrBlank()) {
                    if (!canFullScreen) ProactivePoke.wakeScreen(app)
                    ProactivePoke.haptic(app)
                    ProactiveNotifier.post(app, debugText)
                    chime(app)
                    Log.i(TAG, "调试提醒已发（未经模型）：$debugText")
                    return@Thread
                }
                val result = runBlocking {
                    withTimeout(WORK_TIMEOUT_MS) { ProactivePoke.poke(app, force) }
                }
                Log.i(TAG, "闹钟结果：$result")
                if (result is ProactivePoke.Result.Failed) {
                    ProactiveAlarm.scheduleRetry(app)
                    retried = true
                    Log.i(TAG, "${ProactiveAlarm.RETRY_DELAY_MS / 60_000} 分钟后再试一次")
                }
            } catch (e: Exception) {
                Log.w(TAG, "闹钟执行异常", e)
            } finally {
                // 没排重试就把明天的闹钟排上，保证链条不断
                if (!retried) ProactiveAlarm.scheduleNext(app)
                runCatching { wakeLock?.release() }
                pending.finish()
            }
        }.start()
    }

    /**
     * 响一声。
     *
     * 不用前台服务：Android 16/17 的“后台音频加固”对“持有精确闹钟权限 + 改的是 USAGE_ALARM
     * 音频流”写了豁免条款，[Chime] 正好两条都满足；Android 16 上它本来也只是警告日志。
     */
    private fun chime(context: Context) {
        Chime.play(context)
    }

    private companion object {
        const val TAG = "PokeAlarm"
        const val WAKE_LOCK_TAG = "voiceagent:poke"
        const val WAKE_LOCK_TIMEOUT_MS = 120_000L
        const val WORK_TIMEOUT_MS = 100_000L
    }
}
