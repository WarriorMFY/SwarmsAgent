package com.swarmflow.voiceagent.voice

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import androidx.core.content.ContextCompat

/**
 * 系统语音识别封装。
 *
 * 系统的 SpeechRecognizer 设计上"一次只识别一句话，说完就停"，所以连续对话必须靠外层
 * 重启循环兜住：成功一句交给 [Listener.onFinal]；空结果 / 没听清 / 客户端忙就自己重开。
 *
 * 引擎选择：默认走联网识别（开箱即用）；网络连续失败才切离线识别。反之，离线的语言包
 * 未下载时会报 12/13，此时必须切回联网——否则会永远"在听但听不到"。
 */
class Stt(private val context: Context) : SpeechInput {

    override var listener: SpeechInput.Listener? = null

    /** 系统识别不给实时电平，声波只能靠状态驱动。 */
    override var onLevel: ((Float) -> Unit)? = null

    private val main = Handler(Looper.getMainLooper())
    private var recognizer: SpeechRecognizer? = null
    private var active = false
    private var restarting = false
    private var useOnDevice = false
    private var networkFailures = 0
    private var consecutiveErrors = 0
    private var engineSwitches = 0

    override fun hasPermission(): Boolean = ContextCompat.checkSelfPermission(
        context, Manifest.permission.RECORD_AUDIO
    ) == PackageManager.PERMISSION_GRANTED

    override fun start() {
        if (!hasPermission()) {
            listener?.onFatal("没有麦克风权限")
            return
        }
        active = true
        consecutiveErrors = 0
        engineSwitches = 0
        ensureRecognizer()
        listen()
    }

    /** 停止并关闭麦克风；不会触发 onFinal。 */
    override fun stop() {
        active = false
        restarting = false
        consecutiveErrors = 0
        engineSwitches = 0
        main.removeCallbacksAndMessages(null)
        runCatching { recognizer?.cancel() }
    }

    override fun release() {
        stop()
        runCatching { recognizer?.destroy() }
        recognizer = null
    }

    private fun ensureRecognizer() {
        if (recognizer != null) return
        val created = if (useOnDevice && onDeviceAvailable()) {
            SpeechRecognizer.createOnDeviceSpeechRecognizer(context)
        } else {
            SpeechRecognizer.createSpeechRecognizer(context)
        }
        created.setRecognitionListener(callback)
        recognizer = created
    }

    private fun onDeviceAvailable(): Boolean =
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            SpeechRecognizer.isOnDeviceRecognitionAvailable(context)

    /**
     * 换识别引擎。SpeechRecognizer 创建后改不了引擎，只能销毁重建。
     * 联网识别和离线识别是两套语言数据，任何一个不可用都必须能切到另一个。
     */
    private fun switchEngine(onDevice: Boolean, hint: String) {
        networkFailures = 0
        if (useOnDevice == onDevice) {
            listener?.onErrorHint(hint)
            scheduleRestart(RESTART_LONG)
            return
        }
        // 两个引擎都不行时不能来回切到底：否则"网络错→切离线→语言包错→切回联网"会无限乒乓
        if (engineSwitches >= MAX_ENGINE_SWITCHES) {
            active = false
            listener?.onFatal("系统语音识别不可用（缺中文语言包或网络不通），请检查后重开")
            return
        }
        engineSwitches++
        useOnDevice = onDevice
        runCatching { recognizer?.destroy() }
        recognizer = null
        listener?.onErrorHint(hint)
        if (active) listen()
    }

    private fun listen() {
        if (!active) return
        ensureRecognizer()
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "zh-CN")
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "zh-CN")
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            // 这两个 extra 要求 Int，传 Long 会被系统当成非法值丢弃
            putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 1200)
            putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS, 1200)
        }
        runCatching { recognizer?.startListening(intent) }
            .onFailure { scheduleRestart(RESTART_BUSY) }
    }

    private fun scheduleRestart(delayMs: Long) {
        if (!active || restarting) return
        restarting = true
        main.postDelayed({
            restarting = false
            listen()
        }, delayMs)
    }

    private val callback = object : RecognitionListener {

        override fun onReadyForSpeech(params: Bundle?) {}
        override fun onBeginningOfSpeech() {}
        override fun onRmsChanged(rmsdB: Float) {}
        override fun onBufferReceived(buffer: ByteArray?) {}
        override fun onEndOfSpeech() {}
        override fun onEvent(eventType: Int, params: Bundle?) {}

        override fun onPartialResults(partialResults: Bundle?) {
            val text = partialResults
                ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                ?.firstOrNull()
                .orEmpty()
            if (text.isNotBlank()) {
                consecutiveErrors = 0
                listener?.onPartial(text)
            }
        }

        override fun onResults(results: Bundle?) {
            if (!active) return
            val text = results
                ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                ?.firstOrNull()
                ?.trim()
                .orEmpty()
            if (text.isBlank()) {
                scheduleRestart(RESTART_SHORT)
            } else {
                networkFailures = 0
                consecutiveErrors = 0
                listener?.onFinal(text)
            }
        }

        override fun onError(error: Int) {
            if (!active) return
            // 连续失败到一个程度就不能再无限重试了：继续转下去只是耗电，用户还以为在听。
            // 注意"没听清 / 静音超时"是用户没说话的正常结果，不能计入失败，
            // 否则用户思考几秒就会被踢停。
            val silent = error == SpeechRecognizer.ERROR_NO_MATCH ||
                error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT
            if (!silent && error != SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS) {
                consecutiveErrors++
                if (consecutiveErrors >= MAX_CONSECUTIVE_ERRORS) {
                    active = false
                    listener?.onFatal("识别服务连续失败，已停止。请检查网络或系统语音数据后重开")
                    return
                }
            }
            when (error) {
                SpeechRecognizer.ERROR_NO_MATCH,
                SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> scheduleRestart(RESTART_SHORT)

                SpeechRecognizer.ERROR_RECOGNIZER_BUSY,
                SpeechRecognizer.ERROR_CLIENT -> scheduleRestart(RESTART_BUSY)

                SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> listener?.onFatal("麦克风权限被拒绝")

                ERROR_LANGUAGE_NOT_SUPPORTED,
                ERROR_LANGUAGE_UNAVAILABLE -> {
                    if (useOnDevice) {
                        main.post { switchEngine(onDevice = false, hint = "系统没装中文离线语言包，已改用联网识别") }
                    } else {
                        listener?.onErrorHint("系统缺少中文识别语言包，请在系统设置里下载语音数据")
                        scheduleRestart(RESTART_LONG)
                    }
                }

                SpeechRecognizer.ERROR_NETWORK,
                SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> {
                    networkFailures++
                    if (networkFailures >= 2 && onDeviceAvailable() && !useOnDevice) {
                        main.post { switchEngine(onDevice = true, hint = "网络不稳，已改用离线识别") }
                    } else {
                        listener?.onErrorHint("识别服务需要联网，正在重试")
                        scheduleRestart(RESTART_LONG)
                    }
                }

                else -> scheduleRestart(RESTART_SHORT)
            }
        }
    }

    private companion object {
        const val RESTART_SHORT = 250L
        const val RESTART_BUSY = 600L
        const val RESTART_LONG = 1500L
        const val MAX_CONSECUTIVE_ERRORS = 5
        const val MAX_ENGINE_SWITCHES = 2

        // SpeechRecognizer 里这两个常量没有公开 API 名，只能写字面量
        const val ERROR_LANGUAGE_NOT_SUPPORTED = 12
        const val ERROR_LANGUAGE_UNAVAILABLE = 13
    }
}
