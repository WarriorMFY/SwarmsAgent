package com.swarmflow.voiceagent.memory

import org.json.JSONObject
import java.io.File

data class ChatTurn(val role: String, val text: String, val ts: Long)

fun ChatTurn.toJson(): String = JSONObject().apply {
    put("role", role)
    put("text", text)
    put("ts", ts)
}.toString()

/**
 * 记忆落盘与滚动窗口。
 *
 * 原 agent.py 的做法是"把整份 memory.md 全量当 system 提示词"，桌面端够用，但手机端
 * 每轮都会把成本与延迟线性抬高。这里改成：只带最近 [recent] 条原文 + 一份定期压缩的
 * [summary]，老对话滚出窗口前先被摘要，信息不丢、上下文也不会无限膨胀。
 */
class MemoryStore(dir: File) {

    private val logFile = File(dir, "memory.jsonl")
    private val summaryFile = File(dir, "summary.md")
    private val lock = Any()

    init {
        dir.mkdirs()
    }

    fun all(): List<ChatTurn> = synchronized(lock) { readLocked() }

    fun recent(maxMessages: Int = RECENT_LIMIT): List<ChatTurn> = all().takeLast(maxMessages)

    fun append(role: String, text: String) {
        if (text.isBlank()) return
        synchronized(lock) {
            logFile.appendText(ChatTurn(role, text, System.currentTimeMillis()).toJson() + "\n")
            // 摘要一直失败时兜住磁盘增长：只保留最近的一部分
            if (readLocked().size > MAX_KEEP) {
                val keep = readLocked().takeLast(KEEP_AFTER_TRIM)
                logFile.writeText(keep.joinToString(separator = "\n", postfix = "\n") { it.toJson() })
            }
        }
    }

    fun summary(): String = synchronized(lock) {
        if (summaryFile.exists()) summaryFile.readText().trim() else ""
    }

    /** 是否已经积累了足够多的原文，可以压缩一次。 */
    fun shouldSummarize(): Boolean = all().size >= SUMMARIZE_THRESHOLD

    /** 摘要时待压缩的旧对话（不含要保留的最近几条）。 */
    fun peekOldTurns(keepLast: Int = KEEP_AFTER_SUMMARY): List<ChatTurn> = synchronized(lock) {
        val turns = readLocked()
        if (turns.size <= keepLast) emptyList() else turns.dropLast(keepLast)
    }

    /** 摘要成功后才提交：写摘要 + 裁掉已压缩的原文。摘要失败时原文原样保留。 */
    fun commitSummary(summary: String, keepLast: Int = KEEP_AFTER_SUMMARY) {
        synchronized(lock) {
            val keep = readLocked().takeLast(keepLast)
            logFile.writeText(keep.joinToString(separator = "\n", postfix = "\n") { it.toJson() })
            summaryFile.writeText(summary.trim())
        }
    }

    fun clear() {
        synchronized(lock) {
            logFile.delete()
            summaryFile.delete()
        }
    }

    private fun readLocked(): List<ChatTurn> {
        if (!logFile.exists()) return emptyList()
        return logFile.readLines().mapNotNull { line ->
            if (line.isBlank()) return@mapNotNull null
            val obj = runCatching { JSONObject(line) }.getOrNull() ?: return@mapNotNull null
            val role = obj.optString("role")
            val text = obj.optString("text")
            if (role.isBlank() || text.isBlank()) null else ChatTurn(role, text, obj.optLong("ts"))
        }
    }

    private companion object {
        const val RECENT_LIMIT = 12
        const val SUMMARIZE_THRESHOLD = 20
        const val KEEP_AFTER_SUMMARY = 4
        const val MAX_KEEP = 160
        const val KEEP_AFTER_TRIM = 60
    }
}
