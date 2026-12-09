package com.swarmflow.voiceagent.memory

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

/**
 * 原版记忆的适配层：内部仍然是 [MemoryStore]（最近 12 条 + 摘要压缩），行为一字不改。
 *
 * 只是把"取什么注入、要不要压缩"包装成 [MemoryBackend]，让上层可以在两种模式间切换；
 * 切回窗口模式时，memory.jsonl / summary.md 里的旧数据照旧可用。
 */
class WindowMemoryBackend(dir: File) : MemoryBackend {

    private val store = MemoryStore(dir)

    override val mode = MemoryMode.WINDOW

    override fun payload(): MemoryPayload =
        MemoryPayload(system = null, summary = store.summary(), turns = store.recent())

    override fun append(role: String, text: String) = store.append(role, text)

    override fun clear() = store.clear()

    override fun describe(): String =
        "窗口 ${store.recent().size}/${store.all().size} 条 + 摘要 ${store.summary().length} 字"

    /** 窗口版没有单一文件：按“摘要 + 当前窗口”的 UTF-8 字节数估算。 */
    override fun sizeBytes(): Long =
        store.summary().toByteArray(Charsets.UTF_8).size.toLong() +
            store.recent().sumOf { it.text.toByteArray(Charsets.UTF_8).size.toLong() }

    /** 窗口版直接用 jsonl 里的全部原文（被摘要裁掉的那部分已经不在文件里）。 */
    override fun history(): List<ChatTurn> = store.all()

    /** 与 AgentLoop 原来的 maybeSummarize 一致：够阈值才压缩，失败不提交、原文照旧。 */
    override suspend fun compactIfNeeded(
        complete: suspend (system: String, user: String, maxTokens: Int) -> String?,
        summarySystem: String,
    ) {
        withContext(Dispatchers.IO) {
            if (!store.shouldSummarize()) return@withContext
            val older = store.peekOldTurns()
            if (older.isEmpty()) return@withContext
            val transcript = older.joinToString("\n") { turn ->
                (if (turn.role == "user") "用户：" else "助手：") + turn.text
            }
            val merged = listOf(store.summary(), transcript)
                .filter { it.isNotBlank() }
                .joinToString("\n")
            val newSummary = runCatching { complete(summarySystem, merged, 220) }.getOrNull()
            // 摘要失败就不提交，原文原样保留，下一轮继续尝试
            if (!newSummary.isNullOrBlank()) store.commitSummary(newSummary)
        }
    }
}
