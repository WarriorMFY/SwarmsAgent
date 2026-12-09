package com.swarmflow.voiceagent.voice

/**
 * 语音播报的统一接口。
 *
 * 目前有两个实现：
 * - [Tts]：系统的 TextToSpeech。零体积，但国产 ROM 上经常「有引擎没中文语音包」，
 *   setLanguage 返回 LANG_MISSING_DATA，等于没声音。
 * - [VitsTts]：端内 sherpa-onnx + 中文 VITS 模型，随包分发，装完就能说话。
 *
 * 上层（AgentLoop）只认这个接口，换引擎不影响状态机。
 */
interface Speaker {

    /** 队列播完且模型输出已结束时回调，状态机据此重新开麦。 */
    var onQueueDrained: (() -> Unit)?

    /** 引擎不可用（没语音包 / 初始化失败）。 */
    var onUnavailable: (() -> Unit)?

    /** 播放中的实时音量（0..1），给界面声波用；不实现的引擎保持 null。 */
    var onLevel: ((Float) -> Unit)?

    val isAvailable: Boolean

    fun init()

    fun setRate(value: Float)

    /** 可选音色数；0 表示这个引擎不支持换音色（系统 TTS 的音色由 ROM 决定）。 */
    val voiceCount: Int

    /** 切换音色。id 越界由实现自行收敛，不会抛异常。 */
    fun setVoice(id: Int)

    /** 新一轮回答开始：清掉上一轮残留。 */
    fun beginTurn()

    /** 切出一句就塞一句，内部按队列逐句播。 */
    fun enqueue(sentence: String)

    /** 模型流式输出结束：队列放完后触发 [onQueueDrained]。 */
    fun markStreamEnd()

    fun stopAndClear()

    fun shutdown()
}
