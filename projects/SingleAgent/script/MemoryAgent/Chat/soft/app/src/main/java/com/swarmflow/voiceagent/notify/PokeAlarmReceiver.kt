package com.swarmflow.voiceagent.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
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
        // 谁去点屏有讲究：有全屏通知权限时**不自己点**。屏已亮的情况下系统会把全屏意图降成
        // 一条横幅，卡片要等 10 秒才补（真机/模拟器都复现过），而 MIUI 还会把横幅藏起来。
        // 没权限时才自己亮屏兜底，至少让人看见亮了的锁屏。
        val canFullScreen = ProactiveNotifier.canFullScreen(app)
        if (!canFullScreen) wakeScreen(app)
        Log.i(TAG, "全屏通知权限：$canFullScreen")
        vibrate(context)
        val debugText = intent.getStringExtra(ProactiveAlarm.EXTRA_DEBUG_TEXT)
        Thread {
            var retried = false
            try {
                // 调试：跳过模型，直接走「通知 + 提示音」——只为了单独验锁屏那一段
                if (BuildConfig.DEBUG && !debugText.isNullOrBlank()) {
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

    /** 没全屏通知权限时的兜底：至少把屏幕点亮，让横幅刷得出来。 */
    @Suppress("DEPRECATION")
    private fun wakeScreen(context: Context) {
        runCatching {
            context.getSystemService(PowerManager::class.java)
                ?.newWakeLock(
                    PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
                    "$WAKE_LOCK_TAG:screen",
                )
                // 只是把屏幕点亮给人看，等系统自己的点亮计时接管
                ?.apply { acquire(SCREEN_WAKE_MS) }
        }.onFailure { Log.w(TAG, "点亮屏幕失败", it) }
    }

    /** 锁屏上什么都不显示时，震动是最后一道“有人找你”的提示。 */
    private fun vibrate(context: Context) {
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
        }.onFailure { Log.w(TAG, "震动失败", it) }
    }

    private companion object {
        const val TAG = "PokeAlarm"
        const val WAKE_LOCK_TAG = "voiceagent:poke"
        const val WAKE_LOCK_TIMEOUT_MS = 120_000L
        const val WORK_TIMEOUT_MS = 100_000L
        const val SCREEN_WAKE_MS = 5_000L
        /** 两短一长：和系统默认通知的节奏差不多，不吓人。 */
        val VIBRATE_PATTERN = longArrayOf(0L, 180L, 140L, 180L, 140L, 400L)
    }
}
