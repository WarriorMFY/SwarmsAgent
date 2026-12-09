package com.swarmflow.voiceagent.voice

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Handler
import android.os.Looper
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Log
import java.util.Locale

/**
 * 系统 TTS 的分句队列。
 *
 * 播报不是"一次念一段"：调用方每切出一句就 [enqueue] 一句，这里维护队列并用
 * [UtteranceProgressListener] 逐句推进，所以模型的流式输出可以边生成边念。
 * 队列播完且流已结束时回调 [onQueueDrained]，状态机据此重新开麦。
 *
 * 只是兜底：国产 ROM 上常见「有引擎但没中文语音包」，那时 [isAvailable] 为 false，
 * 由 [VitsTts] 接管。
 */
class Tts(private val context: Context) : Speaker {

    override var onQueueDrained: (() -> Unit)? = null
    override var onUnavailable: (() -> Unit)? = null

    /** 系统 TTS 拿不到播放电平，界面声波退化为状态驱动。 */
    override var onLevel: ((Float) -> Unit)? = null

    private val main = Handler(Looper.getMainLooper())
    private val queue = ArrayDeque<String>()
    private var engine: TextToSpeech? = null
    private var ready = false
    private var speaking = false
    private var streamEnded = false
    private var seq = 0
    private var currentId: String? = null
    private var rate = 1.0f

    override val isAvailable: Boolean get() = ready

    override fun init() {
        if (engine != null) return
        val listener = TextToSpeech.OnInitListener { status -> handleInit(status) }
        engine = TextToSpeech(context.applicationContext, listener)
    }

    private fun handleInit(status: Int) {
        if (status != TextToSpeech.SUCCESS) {
            Log.w(TAG, "TTS 初始化失败: $status")
            onUnavailable?.invoke()
            return
        }
        val tts = engine ?: return
        val result = tts.setLanguage(Locale.SIMPLIFIED_CHINESE)
        tts.setSpeechRate(rate)
        tts.setOnUtteranceProgressListener(progress)
        if (result == TextToSpeech.LANG_MISSING_DATA || result == TextToSpeech.LANG_NOT_SUPPORTED) {
            Log.w(TAG, "缺少中文语音包: $result")
            ready = false
            onUnavailable?.invoke()
        } else {
            ready = true
            main.post { drain() }
        }
    }

    override fun setRate(value: Float) {
        rate = value.coerceIn(0.6f, 1.4f)
        runCatching { engine?.setSpeechRate(rate) }
    }

    /** 系统 TTS 的音色由 ROM 语音包决定，这里没有可切换的项。 */
    override val voiceCount: Int get() = 0

    override fun setVoice(id: Int) = Unit

    /** 新一轮回答开始：清掉上一轮残留。 */
    override fun beginTurn() {
        main.post {
            queue.clear()
            streamEnded = false
        }
    }

    override fun enqueue(sentence: String) {
        val text = sentence.trim()
        if (text.isEmpty()) return
        main.post {
            queue.addLast(text)
            drain()
        }
    }

    /** 模型流式输出结束：队列放完后会触发 onQueueDrained。 */
    override fun markStreamEnd() {
        main.post {
            streamEnded = true
            drain()
        }
    }

    override fun stopAndClear() {
        main.post {
            queue.clear()
            streamEnded = false
            speaking = false
            currentId = null
            runCatching { engine?.stop() }
            abandonFocus()
        }
    }

    override fun shutdown() {
        main.post {
            queue.clear()
            speaking = false
            streamEnded = false
            currentId = null
            runCatching { engine?.stop() }
            runCatching { engine?.shutdown() }
            engine = null
            ready = false
            abandonFocus()
        }
    }

    private fun drain() {
        if (speaking) return
        val next = queue.removeFirstOrNull()
        if (next == null) {
            if (streamEnded) {
                streamEnded = false
                abandonFocus()
                onQueueDrained?.invoke()
            }
            return
        }
        val tts = engine
        if (tts == null || !ready) {
            // 没有可用的播报引擎：丢弃音频，由状态机按"文字模式"继续循环
            queue.clear()
            return
        }
        requestFocus()
        speaking = true
        val id = "u${++seq}"
        currentId = id
        if (tts.speak(next, TextToSpeech.QUEUE_ADD, null, id) != TextToSpeech.SUCCESS) {
            currentId = null
            speaking = false
            drain()
        }
    }

    private fun onUtteranceDone(id: String?) {
        if (currentId != null && id != currentId) return
        currentId = null
        speaking = false
        drain()
    }

    private val progress = object : UtteranceProgressListener() {

        override fun onStart(utteranceId: String?) {}

        override fun onDone(utteranceId: String?) {
            main.post { onUtteranceDone(utteranceId) }
        }

        @Deprecated("Deprecated in Java")
        override fun onError(utteranceId: String?) {
            main.post { onUtteranceDone(utteranceId) }
        }

        override fun onError(utteranceId: String?, errorCode: Int) {
            Log.w(TAG, "TTS 播报失败: $errorCode")
            main.post { onUtteranceDone(utteranceId) }
        }

        override fun onStop(utteranceId: String?, interrupted: Boolean) {
            main.post { onUtteranceDone(utteranceId) }
        }
    }

    // ---- 音频焦点：播报期间压住别的音频，播完释放 ----

    private val audioManager: AudioManager?
        get() = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager

    private var focusRequest: AudioFocusRequest? = null
    private var hasFocus = false

    private fun requestFocus() {
        if (hasFocus) return
        val manager = audioManager ?: return
        val request = focusRequest ?: AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setOnAudioFocusChangeListener { }
            .build()
            .also { focusRequest = it }
        hasFocus = manager.requestAudioFocus(request) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
    }

    private fun abandonFocus() {
        if (!hasFocus) return
        val manager = audioManager
        val request = focusRequest
        if (manager != null && request != null) {
            runCatching { manager.abandonAudioFocusRequest(request) }
        }
        hasFocus = false
    }

    private companion object {
        const val TAG = "Tts"
    }
}
