package com.swarmflow.voiceagent.voice

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.util.Log
import kotlin.concurrent.thread
import kotlin.math.abs
import kotlin.math.sqrt

/**
 * debug 诊断：录一段音，把电平打到 logcat。
 *
 * 用来判断"宿主麦克风 → 虚拟机"这条链路是否真的有声音。
 * 模拟器必须带 `-allow-host-audio` 启动，否则 AudioRecord 读到的全是 0（不报错，只是静音）。
 * 排查识别"没反应"这类问题时，先看这里有没有电平，能省掉一轮瞎猜。
 */
object MicProbe {

    private const val TAG = "MicProbe"
    private const val SAMPLE_RATE = 16_000

    @SuppressLint("MissingPermission")
    fun run(seconds: Int = 8) {
        thread(name = "mic-probe") {
            val minBuf = AudioRecord.getMinBufferSize(
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
            ).coerceAtLeast(SAMPLE_RATE / 5 * 2)
            val record = AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                minBuf,
            )
            if (record.state != AudioRecord.STATE_INITIALIZED) {
                Log.e(TAG, "AudioRecord 初始化失败 state=${record.state}")
                record.release()
                return@thread
            }

            val buffer = ShortArray(minBuf / 2)
            record.startRecording()
            Log.i(TAG, "开始采样 ${seconds}s")

            val deadline = System.currentTimeMillis() + seconds * 1000L
            var peakAll = 0
            while (System.currentTimeMillis() < deadline) {
                val read = record.read(buffer, 0, buffer.size)
                if (read <= 0) continue
                var sum = 0.0
                var peak = 0
                for (i in 0 until read) {
                    val v = buffer[i].toInt()
                    sum += v.toDouble() * v
                    if (abs(v) > peak) peak = abs(v)
                }
                if (peak > peakAll) peakAll = peak
                Log.i(TAG, "rms=${sqrt(sum / read).toInt()} peak=$peak")
                Thread.sleep(200)
            }

            record.stop()
            record.release()
            Log.i(TAG, "采样结束 peakAll=$peakAll ${if (peakAll == 0) "→ 全程静音，宿主麦克风没有进来" else "→ 有声音"}")
        }
    }
}
