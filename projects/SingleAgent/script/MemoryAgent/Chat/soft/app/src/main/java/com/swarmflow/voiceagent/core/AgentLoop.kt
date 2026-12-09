package com.swarmflow.voiceagent.core

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import com.swarmflow.voiceagent.BuildConfig
import com.swarmflow.voiceagent.data.AgentSettings
import com.swarmflow.voiceagent.data.SettingsStore
import com.swarmflow.voiceagent.llm.LlmClient
import com.swarmflow.voiceagent.memory.MemoryStore
import com.swarmflow.voiceagent.voice.Sanitizer
import com.swarmflow.voiceagent.voice.SpeechInput
import com.swarmflow.voiceagent.voice.Speaker
import com.swarmflow.voiceagent.voice.SpeechText
import com.swarmflow.voiceagent.voice.Stt
import com.swarmflow.voiceagent.voice.Tts
import com.swarmflow.voiceagent.voice.VitsTts
import com.swarmflow.voiceagent.voice.VoicePreset
import com.swarmflow.voiceagent.voice.VoskStt
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

enum class AgentState { IDLE, LISTENING, THINKING, SPEAKING, ERROR }

data class AgentUi(
    val state: AgentState = AgentState.IDLE,
    val status: String = "点开始，然后直接说话",
    val heard: String = "",
    val answer: String = "",
    val ttsUnavailable: Boolean = false,
)

/**
 * 语音对话状态机：IDLE → LISTENING → THINKING → SPEAKING → LISTENING …
 *
 * 半双工：一旦用户说完就立刻关麦，等这一轮播报结束才重新开麦，避免把自己的声音
 * 录回去形成自激。整个循环只由 [start] / [pause] 驱动，界面因此可以只留一个按钮。
 */
class AgentLoop(app: Application) : AndroidViewModel(app) {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    private val settingsStore = SettingsStore(app)
    private val memory = MemoryStore(File(app.filesDir, "agent"))
    private val llm = LlmClient { settingsStore.value }
    private val systemTts = Tts(app)
    private val vitsTts = VitsTts(app)

    /**
     * 优先用端内播报：国产 ROM 上非常常见「有 TextToSpeech 但没有中文语音包」，
     * 系统那条路会直接没声音。模型没打进包才退回系统 TTS。
     */
    private val tts: Speaker = if (vitsTts.isModelReady()) vitsTts else systemTts
    private val systemStt = Stt(app)
    private val voskStt = VoskStt(app)

    /**
     * 优先用端内离线识别：系统的 SpeechRecognizer 在国内网络下连不上 Google，
     * 国产 ROM 上也未必提供，靠不住。模型没装才退回系统那条路。
     */
    private val stt: SpeechInput = if (voskStt.isModelReady()) voskStt else systemStt
    private val speech = SpeechText()

    private val _ui = MutableStateFlow(AgentUi())
    val ui: StateFlow<AgentUi> = _ui.asStateFlow()

    private val _settings = MutableStateFlow(settingsStore.value)
    val settings: StateFlow<AgentSettings> = _settings.asStateFlow()

    private var running = false
    private var turnJob: Job? = null
    private var retryJob: Job? = null
    private var summaryJob: Job? = null
    private var spokenSentences = 0
    private val answerBuffer = StringBuilder()

    /** 正在放设置页里的试听；播完要回 IDLE，而不是像对话那样重新开麦。 */
    private var previewPending = false

    init {
        tts.onQueueDrained = {
            when {
                previewPending -> {
                    previewPending = false
                    _ui.update { it.copy(state = AgentState.IDLE, status = "音色试听完成") }
                }
                running -> beginListening()
            }
        }
        tts.onUnavailable = {
            previewPending = false
            val hint = if (tts === vitsTts) {
                "离线播报启动失败，只能用文字回答"
            } else {
                "缺少中文语音包，只能用文字回答"
            }
            _ui.update { it.copy(ttsUnavailable = true, status = hint) }
        }
        tts.init()
        applySpeech()

        stt.listener = object : SpeechInput.Listener {
            override fun onPartial(text: String) {
                if (_ui.value.state == AgentState.LISTENING) {
                    _ui.update { it.copy(heard = text.trim()) }
                }
            }

            override fun onFinal(text: String) = onUserSaid(text)

            override fun onErrorHint(hint: String) {
                if (running) _ui.update { it.copy(status = hint) }
            }

            override fun onFatal(message: String) = failLoop(message, retry = false)
        }
    }

    fun hasMicPermission(): Boolean = stt.hasPermission()

    fun isKeyEncrypted(): Boolean = settingsStore.isEncrypted

    fun reportPermissionDenied() {
        running = false
        _ui.update { it.copy(state = AgentState.IDLE, status = "没有麦克风权限，无法开始") }
    }

    fun toggle() {
        if (running) pause() else start()
    }

    fun start() {
        if (running) return
        if (!settingsStore.value.isReady) {
            _ui.update {
                it.copy(state = AgentState.IDLE, status = "请先在右上角设置里填入 API Key")
            }
            return
        }
        running = true
        retryJob?.cancel()
        beginListening()
    }

    fun pause() {
        running = false
        turnJob?.cancel()
        turnJob = null
        retryJob?.cancel()
        retryJob = null
        stt.stop()
        tts.stopAndClear()
        speech.reset()
        _ui.update { it.copy(state = AgentState.IDLE, status = "已暂停", heard = "") }
    }

    fun updateSettings(newValue: AgentSettings) {
        settingsStore.value = newValue
        _settings.value = settingsStore.value
        applySpeech()
        if (!running && _ui.value.status.startsWith("请先在右上角设置里填入")) {
            _ui.update { it.copy(status = "点开始，然后直接说话") }
        }
    }

    /** 把语速和音色推给播报引擎；系统 TTS 不支持换音色，[Speaker.setVoice] 会自动忽略。 */
    private fun applySpeech(source: AgentSettings = _settings.value) {
        tts.setRate(source.speechRate)
        vitsTts.setVoice(source.voiceIndex)
    }

    /**
     * 设置页里的「试听」：用选中的音色念一句，不经过 LLM、不写记忆。
     *
     * 不落盘——用户可能只是滑过来试听一下，最后没点保存。真正的保存走 [updateSettings]。
     */
    fun previewVoice(settings: AgentSettings) {
        applySpeech(settings)
        if (!tts.isAvailable) {
            _ui.update {
                it.copy(ttsUnavailable = true, status = "端内播报不可用，无法试听音色")
            }
            return
        }
        val voice = VoicePreset.of(settings.voiceIndex)
        previewPending = true
        _ui.update {
            it.copy(state = AgentState.SPEAKING, status = "试听「${voice.label}」音色…")
        }
        tts.beginTurn()
        tts.enqueue(PREVIEW_TEXT)
        tts.markStreamEnd()
    }

    // ---- 循环内部 ----

    /**
     * 调试入口：把一段文字当成"用户说的话"，直接进一轮对话。
     *
     * 仅 debug 包生效，用 `adb shell am start -n com.swarmflow.voiceagent/.MainActivity --es say "..."`
     * 触发，用于在没有可用系统语音识别的设备/模拟器上验证 LLM→流式切句→播报→记忆 链路。
     */
    fun debugSay(text: String) {
        if (!BuildConfig.DEBUG || text.isBlank()) return
        if (!settingsStore.value.isReady) {
            _ui.update { it.copy(state = AgentState.IDLE, status = "请先在右上角设置里填入 API Key") }
            return
        }
        running = true
        onUserSaid(text)
    }

    /**
     * 调试入口：把一段 WAV 当成"用户说的话"，进一轮完整对话。
     *
     * 走的是和真麦克风相同的识别链路，只跳过 AudioRecord——模拟器的宿主音频转发
     * 在部分版本上是死的，没有它就没法在这类环境里验语音。仅 debug 包生效：
     * `adb shell am start -n com.swarmflow.voiceagent/.MainActivity --es wav /sdcard/x.wav`
     */
    fun debugListen(wav: File) {
        if (!BuildConfig.DEBUG) return
        if (!settingsStore.value.isReady) {
            _ui.update { it.copy(state = AgentState.IDLE, status = "请先在右上角设置里填入 API Key") }
            return
        }
        running = true
        _ui.update { it.copy(state = AgentState.LISTENING, status = "正在识别音频…", heard = "") }
        scope.launch {
            val result = withContext(Dispatchers.IO) { runCatching { voskStt.transcribeWav(wav) } }
            val error = result.exceptionOrNull()
            if (error != null) {
                failLoop(error.message ?: "识别失败", retry = false)
                return@launch
            }
            val text = result.getOrDefault("").trim()
            if (text.isBlank()) {
                running = false
                _ui.update { it.copy(state = AgentState.IDLE, status = "这段音频没识别出文字") }
            } else {
                _ui.update { it.copy(heard = text) }
                onUserSaid(text)
            }
        }
    }

    /**
     * 调试入口：直接把一句话念出来，不经过 LLM。
     *
     * 用于验证播报链路本身（尤其是在没有系统中文语音包的设备上）：
     * `adb shell am start -n com.swarmflow.voiceagent/.MainActivity --es speak "测试一下"`
     */
    fun debugSpeak(text: String) {
        if (!BuildConfig.DEBUG || text.isBlank()) return
        speech.reset()
        answerBuffer.setLength(0)
        spokenSentences = 0
        _ui.update { it.copy(state = AgentState.SPEAKING, status = "播报测试", answer = text) }
        tts.beginTurn()
        tts.enqueue(text)
        tts.markStreamEnd()
    }

    /**
     * 调试入口：让多个音色念同一句话并存成 wav，事后用声学指标挑人声。
     * `adb shell am start -n com.swarmflow.voiceagent/.MainActivity --es dump "你好，我是你的语音助手。"`
     */
    fun debugDumpVoices(text: String, step: Int) {
        if (!BuildConfig.DEBUG || text.isBlank()) return
        val dir = java.io.File(getApplication<Application>().filesDir, "voice_samples")
        Thread {
            val n = vitsTts.dumpVoices(text, dir, 0..173 step step.coerceAtLeast(1))
            android.util.Log.i("AgentLoop", "音色样本 $n 个 -> ${dir.absolutePath}")
        }.start()
    }

    /**
     * 调试入口：直接改写设置里的音色下标（0~4），用来在无人值守时逐个验听。
     * `adb shell am start -n com.swarmflow.voiceagent/.MainActivity --es voice 4 --es speak "..."`
     */
    fun debugSetVoice(index: Int) {
        if (!BuildConfig.DEBUG) return
        val clamped = index.coerceIn(0, VoicePreset.entries.size - 1)
        updateSettings(settingsStore.value.copy(voiceIndex = clamped))
    }

    private fun beginListening() {
        if (!running) return
        speech.reset()
        _ui.update { it.copy(state = AgentState.LISTENING, status = "正在听…", heard = "") }
        stt.start()
    }

    private fun onUserSaid(text: String) {
        if (!running) return
        stt.stop()
        turnJob?.cancel()
        tts.beginTurn()
        answerBuffer.setLength(0)
        spokenSentences = 0
        _ui.update {
            it.copy(state = AgentState.THINKING, status = "思考中…", heard = text, answer = "")
        }

        turnJob = scope.launch {
            try {
                val turns = withContext(Dispatchers.IO) { memory.recent() }
                val summary = withContext(Dispatchers.IO) { memory.summary() }
                llm.stream(turns, summary, text).collect { delta ->
                    answerBuffer.append(delta)
                    _ui.update { it.copy(answer = Sanitizer.display(answerBuffer.toString())) }

                    val sentences = speech.feed(delta)
                    if (sentences.isNotEmpty() && _ui.value.state == AgentState.THINKING) {
                        _ui.update { it.copy(state = AgentState.SPEAKING, status = "回答中…") }
                    }
                    speak(sentences)
                }

                speak(speech.flush())
                tts.markStreamEnd()

                val answer = Sanitizer.display(answerBuffer.toString())
                if (answer.isNotBlank()) {
                    withContext(Dispatchers.IO) {
                        memory.append("user", text)
                        memory.append("assistant", answer)
                    }
                }
                _ui.update { it.copy(answer = answer) }
                maybeSummarize()

                if (!tts.isAvailable) {
                    // 只有文字没有声音时，给用户读的时间再重新开麦
                    delay(TEXT_ONLY_DWELL_MS)
                    if (running) beginListening()
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                failLoop(e.message ?: "调用失败", retry = true)
            }
        }
    }

    /** 单轮最多念 [MAX_SPOKEN_SENTENCES] 句，防止模型长篇大论念不完；超出部分只留在屏幕上。 */
    private fun speak(sentences: List<String>) {
        if (sentences.isEmpty() || spokenSentences >= MAX_SPOKEN_SENTENCES) return
        val room = MAX_SPOKEN_SENTENCES - spokenSentences
        sentences.take(room).forEach {
            tts.enqueue(it)
            spokenSentences++
        }
    }

    private fun failLoop(message: String, retry: Boolean) {
        stt.stop()
        tts.stopAndClear()
        if (!retry) {
            running = false
            _ui.update { it.copy(state = AgentState.IDLE, status = message) }
            return
        }
        _ui.update { it.copy(state = AgentState.ERROR, status = message) }
        if (!running) return
        retryJob?.cancel()
        retryJob = scope.launch {
            delay(RETRY_DELAY_MS)
            if (running) beginListening()
        }
    }

    private suspend fun maybeSummarize() {
        if (summaryJob?.isActive == true) return
        if (!withContext(Dispatchers.IO) { memory.shouldSummarize() }) return
        summaryJob = scope.launch {
            val older = withContext(Dispatchers.IO) { memory.peekOldTurns() }
            if (older.isEmpty()) return@launch
            val transcript = older.joinToString("\n") { turn ->
                (if (turn.role == "user") "用户：" else "助手：") + turn.text
            }
            val previous = withContext(Dispatchers.IO) { memory.summary() }
            val merged = listOf(previous, transcript)
                .filter { it.isNotBlank() }
                .joinToString("\n")
            val newSummary = runCatching { llm.complete(SUMMARY_SYSTEM, merged, 220) }.getOrNull()
            // 摘要失败就不提交，原文原样保留，下一轮继续尝试
            if (!newSummary.isNullOrBlank()) {
                withContext(Dispatchers.IO) { memory.commitSummary(newSummary) }
            }
        }
    }

    override fun onCleared() {
        running = false
        stt.release()
        tts.shutdown()
        scope.cancel()
        super.onCleared()
    }

    private companion object {
        const val RETRY_DELAY_MS = 2000L
        const val TEXT_ONLY_DWELL_MS = 1500L
        const val MAX_SPOKEN_SENTENCES = 6

        /** 试听用的句子：长度适中，话头话尾都有，能听出语气和尾音。 */
        const val PREVIEW_TEXT = "你好，我是你的语音助手，有什么可以帮你？"

        val SUMMARY_SYSTEM = """
            你在压缩一段语音对话的记忆。
            请输出不超过 120 字的中文摘要，只保留：用户身份与偏好、已确认的事实、尚未完成的事。
            不要寒暄，不要 Markdown，不要罗列超过三行。
        """.trimIndent()
    }
}
