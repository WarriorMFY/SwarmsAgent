package com.swarmflow.voiceagent.memory

/**
 * 本轮要注入给 LLM 的记忆载荷。
 *
 * [system] 非空 = 严格版：整段文本直接当 system，上层不再拼接任何固定人设，
 * 这就是"memory.md 是唯一提示词"的落地点。[summary] / [turns] 只在窗口版使用，
 * 严格版恒为空。
 */
data class MemoryPayload(
    val system: String?,
    val summary: String = "",
    val turns: List<ChatTurn> = emptyList(),
)

/** 记忆模式：严格版（memory.md 全量注入）与原版（滚动窗口 + 摘要）二选一。 */
enum class MemoryMode(val id: String, val label: String) {
    STRICT("strict", "memory.md 全量"),
    WINDOW("window", "窗口 + 摘要");

    companion object {
        /** 默认走严格版：与 agent.py 的"案例0"保持一致。 */
        val DEFAULT: MemoryMode = MemoryMode.STRICT

        fun of(id: String?): MemoryMode =
            MemoryMode.entries.firstOrNull { it.id.equals(id?.trim(), ignoreCase = true) } ?: DEFAULT
    }
}

/**
 * 记忆后端：把"记忆怎么存、怎么注入、要不要压缩"从 AgentLoop 里解耦出来。
 *
 * 两个实现互不影响，可随时切换：
 * - [MemoryFileStore]：严格版，memory.md 全文持续注入、不压缩、不裁剪；
 * - [WindowMemoryBackend]：原版，最近若干条原文 + LLM 摘要（内部仍是 MemoryStore，行为不变）。
 *
 * 线程约定：除 [compactIfNeeded] 外都是普通函数，调用方负责放到 IO 线程；
 * [compactIfNeeded] 内部自己切 IO，因为它要跑在协程里。
 */
interface MemoryBackend {

    val mode: MemoryMode

    /** 取本轮注入内容，每轮对话调用一次。 */
    fun payload(): MemoryPayload

    /** 一轮结束后落盘。 */
    fun append(role: String, text: String)

    fun clear()

    /** 给界面/调试看的一行状态。 */
    fun describe(): String

    /**
     * 完整对话历史，给文字聊天界面显示用。
     * 严格版解析 memory.md 的对话流水；窗口版只有没被摘要裁掉的原文。
     */
    fun history(): List<ChatTurn> = emptyList()

    /**
     * 严格版的“出厂设定”正文（memory.md 第一段）。
     * 它和对话流水一样都是 memory.md 的内容，打字界面会把它作为列表头部展示。
     */
    fun preamble(): String = ""

    /**
     * 当前记忆占用（字节），给“用量进度”用。
     * 严格版就是 memory.md 的真实文件大小；窗口版只能给估算值（摘要 + 当前窗口）。
     */
    fun sizeBytes(): Long = 0L

    /**
     * 窗口版的压缩入口；严格版是空实现（不压缩就是不压缩）。
     *
     * @param complete 非流式调用，由上层注入，记忆层因此不依赖具体的 LLM 客户端。
     */
    suspend fun compactIfNeeded(
        complete: suspend (system: String, user: String, maxTokens: Int) -> String?,
        summarySystem: String,
    )
}
