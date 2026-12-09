package com.swarmflow.voiceagent.voice

/**
 * 语音输入的统一接口。
 *
 * 目前有两个实现：
 * - [Stt]：系统的 SpeechRecognizer，一次一句，靠外层重启循环兜住
 * - [VoskStt]：端内离线识别，自带中文模型，不依赖任何网络服务
 *
 * 上层（AgentLoop）只认这个接口，换引擎不影响状态机。
 */
interface SpeechInput {

    interface Listener {
        fun onPartial(text: String)
        fun onFinal(text: String)
        fun onErrorHint(hint: String)
        fun onFatal(message: String)
    }

    var listener: Listener?

    /** 实时音量（0..1），给界面声波用；不实现的引擎保持 null。 */
    var onLevel: ((Float) -> Unit)?

    fun hasPermission(): Boolean
    fun start()
    fun stop()
    fun release()
}
