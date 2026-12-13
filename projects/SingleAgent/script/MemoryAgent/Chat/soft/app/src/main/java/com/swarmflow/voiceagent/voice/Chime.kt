package com.swarmflow.voiceagent.voice

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.media.ToneGenerator
import android.util.Log

/**
 * 提醒到点的那一声。
 *
 * 为什么自己播而不交给通知渠道：实测这台机器上渠道自带的通知音没响过，
 * 而进程被冻结时我们也无从得知它响没响。自己播至少能在日志里留下证据。
 *
 * 为什么走闹钟声道：Android 16 起平台的“后台音频加固”会给后台播放的包打一条
 * `AudioHardening background playback would be muted`（16 只警告，17 开始真静音）。
 * 官方给的豁免是：应用持有精确闹钟权限、且改的是 `USAGE_ALARM` 音频流—
 * 我们正好两条都满足（[com.swarmflow.voiceagent.notify.ProactiveAlarm] 用的是 USE_EXACT_ALARM）。
 * 顺带的好处：闹钟声道会跳过勿扰、跟着闹钟音量走，正是“重要提醒”应有的分量。
 *
 * 声音源用系统默认通知音；解析不到就退回一声蜂鸣，保证至少有个动静。
 */
object Chime {

    private var player: MediaPlayer? = null

    fun play(context: Context) {
        val uri = runCatching {
            RingtoneManager.getActualDefaultRingtoneUri(context, RingtoneManager.TYPE_NOTIFICATION)
        }.getOrNull()
        if (uri != null && playUri(context, uri)) return
        beep()
    }

    /** @return 真的放出声了没有 */
    private fun playUri(context: Context, uri: android.net.Uri): Boolean = runCatching {
        player?.release()
        val mp = MediaPlayer()
        mp.setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ALARM)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build(),
        )
        // 双保险：老实现（部分 ROM）只认 legacy stream
        @Suppress("DEPRECATION")
        mp.setAudioStreamType(AudioManager.STREAM_ALARM)
        mp.setDataSource(context, uri)
        mp.prepare()
        mp.start()
        player = mp
        Log.i(TAG, "chime played: $uri")
        true
    }.getOrElse {
        Log.w(TAG, "系统通知音放不出来：$uri", it)
        false
    }

    private fun beep() {
        runCatching {
            ToneGenerator(AudioManager.STREAM_ALARM, VOLUME).startTone(
                ToneGenerator.TONE_PROP_BEEP2,
                BEEP_MS,
            )
            Log.i(TAG, "chime beep")
        }.onFailure { Log.w(TAG, "蜂鸣也失败", it) }
    }

    private const val TAG = "Chime"
    private const val VOLUME = 90
    private const val BEEP_MS = 300
}
