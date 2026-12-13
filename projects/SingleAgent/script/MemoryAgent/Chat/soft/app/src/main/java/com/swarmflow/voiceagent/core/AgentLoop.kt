package com.swarmflow.voiceagent.core

import android.app.Application
import android.util.Log
import androidx.lifecycle.AndroidViewModel
import com.swarmflow.voiceagent.BuildConfig
import com.swarmflow.voiceagent.data.AgentPrompt
import com.swarmflow.voiceagent.data.AgentSettings
import com.swarmflow.voiceagent.data.PokeStore
import com.swarmflow.voiceagent.data.SettingsStore
import com.swarmflow.voiceagent.notify.ProactiveAlarm
import com.swarmflow.voiceagent.notify.ProactiveNotifier
import com.swarmflow.voiceagent.notify.ProactivePoke
import com.swarmflow.voiceagent.llm.LlmClient
import com.swarmflow.voiceagent.memory.MemoryBackend
import com.swarmflow.voiceagent.memory.MemoryBackends
import com.swarmflow.voiceagent.memory.MemoryMode
import com.swarmflow.voiceagent.memory.MemoryModeStore
import com.swarmflow.voiceagent.voice.Chime
import com.swarmflow.voiceagent.voice.Sanitizer
import com.swarmflow.voiceagent.voice.SherpaStt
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
import java.time.Duration
import java.time.LocalDate
import java.time.LocalDateTime

enum class AgentState { IDLE, LISTENING, THINKING, SPEAKING, ERROR, LONG_LISTENING }

/** 打字聊天的一条消息；role 与 LLM 一致（user / assistant）。 */
data class ChatMessage(val role: String, val text: String)

/** 打字界面状态：[streaming] 是正在流式接收的回答，空串表示没有在收。 */
data class ChatUi(
    val messages: List<ChatMessage> = emptyList(),
    val streaming: String = "",
    val busy: Boolean = false,
    /** memory.md 的出厂设定正文，作为列表头部展示（和对话一样都是记忆内容）。 */
    val preamble: String = "",
)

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
    private val pokeStore = PokeStore(app)

    /** 记忆模式的持久化开关（独立 SharedPreferences，不碰 AgentSettings）。 */
    private val modeStore = MemoryModeStore(app)
    private val _memoryMode = MutableStateFlow(modeStore.load())

    /** 当前记忆模式：严格版 = memory.md 全量注入，窗口版 = 原实现。 */
    val memoryMode: StateFlow<MemoryMode> = _memoryMode.asStateFlow()

    private val memoryDir = File(app.filesDir, "agent")

    /** 记忆后端可切换，注入/落盘/压缩都走同一套 [MemoryBackend] 接口。 */
    private var memory: MemoryBackend = MemoryBackends.create(_memoryMode.value, memoryDir)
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
    private val sherpaStt = SherpaStt(app)

    /**
     * 识别引擎三选一：优先端内流式 Paraformer，其次旧的 Vosk（模型还在就当兜底），
     * 都没有才退回系统 SpeechRecognizer。换引擎不影响状态机——[SpeechInput] 就四个回调。
     */
    private val stt: SpeechInput = when {
        sherpaStt.isModelReady() -> sherpaStt
        voskStt.isModelReady() -> voskStt
        else -> systemStt
    }
    private val speech = SpeechText()

    private val _ui = MutableStateFlow(AgentUi())
    val ui: StateFlow<AgentUi> = _ui.asStateFlow()

    private val _settings = MutableStateFlow(settingsStore.value)
    val settings: StateFlow<AgentSettings> = _settings.asStateFlow()

    /** 记忆占用字节（严格模式 = memory.md 真实大小），左上角用量条用。 */
    private val _memoryBytes = MutableStateFlow(0L)
    val memoryBytes: StateFlow<Long> = _memoryBytes.asStateFlow()

    /** 打字聊天状态：与语音共用同一份记忆，但 UI 是独立的。 */
    private val _chat = MutableStateFlow(ChatUi())
    val chat: StateFlow<ChatUi> = _chat.asStateFlow()
    private var chatJob: Job? = null

    /** 主动消息的未读数：打字页开着时恒为 0，否则顶部栏亮红点。 */
    private val _unread = MutableStateFlow(0)
    val unread: StateFlow<Int> = _unread.asStateFlow()

    /** 打字页是否在前台。由 [com.swarmflow.voiceagent.ui.ChatScreen] 的生命周期回写。 */
    @Volatile
    private var chatVisible = false

    /** 实时音量（0..1）：识别与播报两条链路都会往里推，界面拿它驱动声波。 */
    private val _level = MutableStateFlow(0f)
    val level: StateFlow<Float> = _level.asStateFlow()
    @Volatile
    private var smoothLevel = 0f

    private var running = false

    /** 长句模式：持续侦听、逐句累积，用户点「结束」才提交。 */
    private var longSession = false
    private val longBuffer = StringBuilder()
    private var longTimeoutJob: Job? = null
    private var turnJob: Job? = null
    private var retryJob: Job? = null
    private var summaryJob: Job? = null
    private var spokenSentences = 0
    private val answerBuffer = StringBuilder()

    /** 主动提醒的时钟任务、以及本次进程里连续失败了几次。 */
    private var pokeClockJob: Job? = null
    private var pokeJob: Job? = null
    @Volatile
    private var pokeFails = 0

    /** 点通知要直接落到打字页：界面订阅它，消费完置回 false。 */
    private val _openChat = MutableStateFlow(false)
    val openChat: StateFlow<Boolean> = _openChat.asStateFlow()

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
                // 长句模式：播完就回待机，不自动开麦（等用户再长按）
                _ui.value.state == AgentState.SPEAKING ->
                    _ui.update {
                        it.copy(state = AgentState.IDLE, status = "点开始，然后直接说话")
                    }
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
        _memoryBytes.value = runCatching { memory.sizeBytes() }.getOrDefault(0L)
        refreshChatHistory()
        startPokeClock()
        // 屏幕一灭进程就会被冻结，进程内时钟靠不住；真正准点的是这条系统闹钟
        if (settingsStore.value.proactiveEnabled) ProactiveAlarm.scheduleNext(getApplication())

        // 电平从具体引擎推上来，界面只关心一个 0..1 的值
        stt.onLevel = { pushLevel(it) }
        tts.onLevel = { pushLevel(it) }

        stt.listener = object : SpeechInput.Listener {
            override fun onPartial(text: String) {
                if (_ui.value.state == AgentState.LISTENING ||
                    _ui.value.state == AgentState.LONG_LISTENING
                ) {
                    // 打日志是为了调麦时能看出“到底采到声音没有”，UI 上也同步显示
                    Log.i(TAG, "partial: $text")
                    _ui.update { it.copy(heard = text.trim()) }
                }
            }

            override fun onFinal(text: String) {
                Log.i(TAG, "final: $text")
                if (longSession) {
                    // 长句模式：逐句累积，不提交，等用户点「结束」
                    if (longBuffer.isNotEmpty()) longBuffer.append('，')
                    longBuffer.append(text)
                    _ui.update { it.copy(heard = longBuffer.toString()) }
                } else {
                    onUserSaid(text)
                }
            }

            override fun onErrorHint(hint: String) {
                if (running) _ui.update { it.copy(status = hint) }
            }

            override fun onFatal(message: String) = failLoop(message, retry = false)
        }
    }

    fun hasMicPermission(): Boolean = stt.hasPermission()

    /** 播报引擎支持几种音色；MeloTTS 是单说话人，设置页据此隐藏音色按钮。 */
    val voiceCount: Int get() = tts.voiceCount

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
        longSession = false
        longBuffer.setLength(0)
        longTimeoutJob?.cancel()
        longTimeoutJob = null
        smoothLevel = 0f
        _level.value = 0f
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
        // 开关或 Key 变了，下一发闹钟重新排：关掉就不必再叫醒系统
        if (newValue.proactiveEnabled) ProactiveAlarm.scheduleNext(getApplication())
        else ProactiveAlarm.cancel(getApplication())
        if (!running && _ui.value.status.startsWith("请先在右上角设置里填入")) {
            _ui.update { it.copy(status = "点开始，然后直接说话") }
        }
    }

    /**
     * 切换记忆实现：严格版（memory.md 全量注入、不压缩）↔ 窗口版（原实现）。
     *
     * 两个后端共用 filesDir/agent 目录，切回来时各自的记忆都还在；对话进行中切换会先暂停。
     */
    fun setMemoryMode(mode: MemoryMode) {
        if (running) pause()
        modeStore.save(mode)
        _memoryMode.value = mode
        memory = MemoryBackends.create(mode, memoryDir)
        _memoryBytes.value = runCatching { memory.sizeBytes() }.getOrDefault(0L)
        refreshChatHistory()
        _ui.update { it.copy(status = "记忆模式：" + mode.label) }
    }

    /** 一行记忆状态（内容/字节数/窗口条数），供设置页或调试查看。 */
    fun memoryState(): String = memory.describe()

    /**
     * 电平平滑：上升快（说话立刻反应）、下降慢（像音频表的回弹），
     * 否则 100ms 一次的 RMS 会让波纹一跳一跳的，不丝滑。
     */
    private fun pushLevel(raw: Float) {
        var v = raw.coerceIn(0f, 1f)
        // 底噪不参与驱动：安静时保持恒定基线，波纹才是匀速的呼吸而不是抖
        if (v < NOISE_GATE) v = 0f
        val coeff = if (v > smoothLevel) 0.45f else 0.06f
        smoothLevel += (v - smoothLevel) * coeff
        _level.value = smoothLevel
    }

    /**
     * 刷新文字聊天的历史。
     *
     * 打字界面进来时调一次：语音轮次也会写进同一份记忆，所以这里永远是
     * 语音和打字合并后的完整对话。
     */
    fun refreshChatHistory() {
        scope.launch { loadChatHistory() }
    }

    /**
     * 同上，但可挂起：打字界面进来时先等历史加载完再渲染列表，
     * 否则会先画出顶部再滑到底，切换那一下很闪。
     */
    suspend fun loadChatHistory() {
        val snapshot = withContext(Dispatchers.IO) {
            runCatching { memory.preamble() to memory.history() }
                .getOrDefault("" to emptyList())
        }
        _chat.update {
            it.copy(
                preamble = snapshot.first,
                messages = snapshot.second.map { t -> ChatMessage(t.role, t.text) },
            )
        }
    }

    /**
     * 打字模式：只走「输入 → LLM → 输出」，不经过识别和播报。
     *
     * 记忆与语音共用：这里落盘的内容下一轮语音也能看到，反之亦然。
     */
    fun sendText(text: String) {
        val content = text.trim()
        if (content.isEmpty() || _chat.value.busy) return
        if (!settingsStore.value.isReady) {
            _ui.update { it.copy(status = "请先在右上角设置里填入 API Key") }
            return
        }
        _chat.update {
            it.copy(
                messages = it.messages + ChatMessage("user", content),
                streaming = "",
                busy = true,
            )
        }
        chatJob?.cancel()
        chatJob = scope.launch {
            try {
                val payload = withContext(Dispatchers.IO) { memory.payload() }
                // 打字通道的要求单独追加：允许正常长度，但仍然纯文本
                val system = payload.system?.let { it + "\n\n" + AgentPrompt.TEXT_SUFFIX }
                val reply = system?.let { llm.streamWithSystem(it, content) }
                    ?: llm.stream(payload.turns, payload.summary, content, AgentPrompt.TEXT_SUFFIX)
                val buffer = StringBuilder()
                reply.collect { delta ->
                    buffer.append(delta)
                    _chat.update { it.copy(streaming = buffer.toString()) }
                }
                val answer = buffer.toString().trim()
                if (answer.isNotBlank()) {
                    withContext(Dispatchers.IO) {
                        memory.append("user", content)
                        memory.append("assistant", answer)
                        _memoryBytes.value = memory.sizeBytes()
                    }
                }
                _chat.update {
                    it.copy(
                        messages = it.messages + ChatMessage("assistant", answer),
                        streaming = "",
                        busy = false,
                    )
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _chat.update {
                    it.copy(
                        streaming = "",
                        busy = false,
                        messages = it.messages + ChatMessage(
                            "assistant",
                            "（连接失败：${e.message ?: "未知错误"}）",
                        ),
                    )
                }
            }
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

    // ---- 主动提醒 ----

    /** 打字页是否在前台：人在打字页时收到的主动消息不算未读。 */
    fun setChatVisible(visible: Boolean) {
        chatVisible = visible
        Log.i(TAG, "打字页可见 = $visible")
        if (visible) {
            _unread.value = 0
            ProactiveNotifier.cancel(getApplication<Application>())
        }
    }

    fun requestOpenChat() {
        _openChat.value = true
    }

    fun consumeOpenChat() {
        _openChat.value = false
    }

    /**
     * 主动提醒的兜底轮询：每分钟看一眼「现在是不是已经过了某个固定时点」。
     *
     * 它只在应用醒着时跑得到——屏幕一灭，进程会被系统冻结（cached app freezer），
     * 实测关屏十分钟里一次心跳都没有。所以准点靠 [ProactiveAlarm] 的系统闹钟，
     * 这里只负责两件事：闹钟被系统吞掉时兜底，以及人正在用手机时不必等下一次闹钟。
     *
     * 「这个插槽处理过没有」记在 [PokeStore] 里，跨进程重启也不会重复。
     */
    private fun startPokeClock() {
        if (pokeClockJob?.isActive == true) return
        pokeClockJob = scope.launch {
            var tick = 0
            while (true) {
                tick++
                // 心跳：锁屏/深睡时它会不会停，只能靠这行日志看
                Log.d(TAG, "poke 轮询 #$tick ${LocalDateTime.now().toLocalTime().withNano(0)}")
                maybePokeByClock()
                delay(POKE_TICK_MS)
            }
        }
    }

    private fun maybePokeByClock() {
        val settings = _settings.value
        if (!settings.proactiveEnabled || !settings.isReady) return
        val now = LocalDateTime.now()
        val due = ProactivePlan.due(now) ?: return
        // 轮询每分钟都跑：这个插槽已经问过了就等到下一个，别反复打模型
        if (pokeStore.lastSlot() == due.toString()) return
        if (Duration.between(due, now) > ProactivePlan.GRACE) return
        // 连续失败就别每分钟重打模型：留给下一次系统闹钟或重启后再试
        if (pokeFails >= MAX_POKE_FAILS) return
        Log.i(TAG, "poke 轮询：到点 ${due.toLocalTime()}，现在 ${now.toLocalTime().withNano(0)}")
        pokeNow()
    }

    /**
     * 主动发一条消息：只走「记忆 → LLM → 打字气泡」，**不碰 tts、不碰语音状态机**。
     *
     * 真正的请求、落盘、通知都在 [ProactivePoke] 里（系统闹钟那条路也用它），
     * 这里只做界面才有的事：让路、画气泡、维护未读红点。
     *
     * @param force 仅 debug 入口用：绕过开关，用来单独验内容质量。
     */
    fun pokeNow(force: Boolean = false) {
        if (pokeJob?.isActive == true) {
            Log.i(TAG, "poke 跳过：上一次还没跑完")
            return
        }
        if (!force && !_settings.value.proactiveEnabled) {
            Log.i(TAG, "poke 跳过：开关关闭")
            return
        }
        if (!_settings.value.isReady) {
            Log.i(TAG, "poke 跳过：还没填 API Key")
            return
        }
        if (_chat.value.busy || _ui.value.state != AgentState.IDLE) {
            // 正在对话就不插嘴：系统闹钟与下一次轮询都会再来
            Log.i(TAG, "poke 让路：正在对话")
            return
        }
        pokeJob = scope.launch {
            when (val result = ProactivePoke.poke(getApplication(), force, quiet = true)) {
                is ProactivePoke.Result.Sent -> {
                    pokeFails = 0
                    val bytes = withContext(Dispatchers.IO) { memory.sizeBytes() }
                    _memoryBytes.value = bytes
                    _chat.update { it.copy(messages = it.messages + ChatMessage("assistant", result.text)) }
                    if (chatVisible) {
                        // 人就在打字页：通知没意义，收掉只留气泡
                        ProactiveNotifier.cancel(getApplication())
                    } else {
                        _unread.update { it + 1 }
                    }
                }

                ProactivePoke.Result.Silent -> pokeFails = 0

                is ProactivePoke.Result.Failed -> {
                    pokeFails++
                    Log.w(TAG, "poke 失败（本次进程第 $pokeFails 次），等下一次闹钟或轮询")
                }

                ProactivePoke.Result.Skipped -> Unit
            }
        }
    }

    /**
     * 调试入口：立刻跑一次主动提醒，不等整点。
     * - `--es poke now`：走真实逻辑（受开关约束，用来验开关）
     * - `--es poke force`：绕过开关，只验内容质量
     */
    fun debugPoke(force: Boolean = false) {
        if (!BuildConfig.DEBUG) return
        pokeNow(force = force)
    }

    /**
     * 调试入口：只响一声提示音，不调模型、不写记忆。
     * `adb shell am start -n com.swarmflow.voiceagent/.MainActivity --es chime 1`
     */
    fun debugChime() {
        if (!BuildConfig.DEBUG) return
        Log.i(TAG, "chime 调试触发")
        Chime.play(getApplication<Application>())
    }

    /**
     * 调试入口：直接开关重要事宜提醒，用来验开关真的挡得住。
     * `adb shell am start -n com.swarmflow.voiceagent/.MainActivity --es proactive on|off`
     */
    fun debugProactive(on: Boolean) {
        if (!BuildConfig.DEBUG) return
        updateSettings(settingsStore.value.copy(proactiveEnabled = on))
        Log.i(TAG, "proactive = $on")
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
        // 识别本身不需要 Key：没填 Key 时也应该先把音频转成文字，
        // 后面的 LLM 调用会按正常路径报错，正好只验证识别这一段
        running = true
        _ui.update { it.copy(state = AgentState.LISTENING, status = "正在识别音频…", heard = "") }
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                runCatching {
                    // 跟真麦克风用同一个引擎，否则调试结果和线上不是一回事
                    when (val engine = stt) {
                        is SherpaStt -> engine.transcribeWav(wav)
                        is VoskStt -> engine.transcribeWav(wav)
                        else -> throw IllegalStateException("当前识别引擎不支持离线音频")
                    }
                }
            }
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
        // 每轮开麦前把波形归零，避免上一轮的高电平残留
        smoothLevel = 0f
        _level.value = 0f
        speech.reset()
        _ui.update { it.copy(state = AgentState.LISTENING, status = "正在听…", heard = "") }
        stt.start()
    }

    private fun onUserSaid(text: String) {
        if (!running) return
        stt.stop()
        submitUtterance(text, long = false)
    }

    /**
     * 长句模式：持续侦听，把用户说的每句话累积起来，直到手动点「结束」。
     *
     * 和短句模式的差别：不自动断句提交、不播报中间结果，只在结束时把整段话一次性交给 LLM，
     * 回答也允许更完整（提示词用 [AgentPrompt.VOICE_LONG_SUFFIX]）。
     */
    fun beginLongListening() {
        if (longSession) return
        if (running) pause()
        if (!settingsStore.value.isReady) {
            _ui.update {
                it.copy(state = AgentState.IDLE, status = "请先在右上角设置里填入 API Key")
            }
            return
        }
        running = true
        longSession = true
        longBuffer.setLength(0)
        _ui.update {
            it.copy(
                state = AgentState.LONG_LISTENING,
                status = "持续侦听中…说完点「发送」",
                heard = "",
                answer = "",
            )
        }
        stt.start()
        // 超时保护：一直不说话也不至于永远挂着麦
        longTimeoutJob?.cancel()
        longTimeoutJob = scope.launch {
            delay(LONG_SESSION_TIMEOUT_MS)
            if (longSession) endLongListening()
        }
    }

    /** 结束长句会话：把累积的文本一次性提交；空文本直接回待机。 */
    fun endLongListening() {
        if (!longSession) return
        longSession = false
        longTimeoutJob?.cancel()
        longTimeoutJob = null
        stt.stop()
        val text = longBuffer.toString().trim()
        longBuffer.setLength(0)
        running = false
        if (text.isEmpty()) {
            _ui.update { it.copy(state = AgentState.IDLE, status = "这段没有听到内容") }
            return
        }
        submitUtterance(text, long = true)
    }

    /** 一轮语音问答：短句/长句共用，只有通道后缀不同，落盘与播报逻辑一模一样。 */
    private fun submitUtterance(text: String, long: Boolean) {
        turnJob?.cancel()
        tts.beginTurn()
        answerBuffer.setLength(0)
        spokenSentences = 0
        _ui.update {
            it.copy(state = AgentState.THINKING, status = "思考中…", heard = text, answer = "")
        }

        turnJob = scope.launch {
            try {
                // 注入什么由后端决定：严格版把 memory.md 全文当 system；窗口版给摘要 + 最近若干条
                val payload = withContext(Dispatchers.IO) { memory.payload() }
                // 语音通道的格式/长度要求单独追加，不写进记忆文件
                val suffix = if (long) AgentPrompt.VOICE_LONG_SUFFIX else AgentPrompt.VOICE_SUFFIX
                val system = payload.system?.let { it + "\n\n" + suffix }
                val reply = system?.let { llm.streamWithSystem(it, text) }
                    ?: llm.stream(payload.turns, payload.summary, text, suffix)
                reply.collect { delta ->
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
                        // 刷得晚一点没关系，但必须在一轮落盘后，否则用量条会慢一拍
                        _memoryBytes.value = memory.sizeBytes()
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

    /** 压缩交给当前后端：严格版是空实现（不压缩），窗口版才是原来的摘要逻辑。 */
    private suspend fun maybeSummarize() {
        if (summaryJob?.isActive == true) return
        summaryJob = scope.launch {
            memory.compactIfNeeded(
                complete = { system, user, maxTokens -> llm.complete(system, user, maxTokens) },
                summarySystem = SUMMARY_SYSTEM,
            )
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
        const val TAG = "AgentLoop"
        const val RETRY_DELAY_MS = 2000L
        const val TEXT_ONLY_DWELL_MS = 1500L
        const val MAX_SPOKEN_SENTENCES = 6

        /** 长句模式的超时保护：到时间自动结束并提交，避免麦克风一直挂着。 */
        const val LONG_SESSION_TIMEOUT_MS = 120_000L

        /** 底噪门限：低于它当安静处理，避免波纹随环境噪声小幅抖动。 */
        const val NOISE_GATE = 0.12f

        /** 试听用的句子：长度适中，话头话尾都有，能听出语气和尾音。 */
        const val PREVIEW_TEXT = "你好，我是你的聊天助手，有什么可以帮你？"

        /** 兜底轮询间隔：只在应用醒着时跑得到，准点靠系统闹钟。 */
        const val POKE_TICK_MS = 60_000L

        /** 一次失败后最多再试几次，避免拿一个坏 Key 每分钟重打模型。 */
        const val MAX_POKE_FAILS = 5

        val SUMMARY_SYSTEM = """
            你在压缩一段语音对话的记忆。
            请输出不超过 120 字的中文摘要，只保留：用户身份与偏好、已确认的事实、尚未完成的事。
            不要寒暄，不要 Markdown，不要罗列超过三行。
        """.trimIndent()
    }
}
