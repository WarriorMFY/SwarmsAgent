package com.swarmflow.voiceagent.memory

import com.swarmflow.voiceagent.data.AgentPrompt
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 严格版记忆：与 agent.py 的"案例0"逐条对齐。
 *
 * 规则只有三条：
 * 1. 整份 memory.md 原样当 system 注入，每轮都发全量；
 * 2. 不裁剪、不摘要、不压缩，窗口满了就让它满（上层调用会报错，与桌面端一致）；
 * 3. 人设与约束也写在 memory.md 里，代码里不存在第二份提示词——这就是"唯一提示词"。
 *
 * 追加格式与 agent.py 完全相同（`- [MM-dd HH:mm] 用户：xxx` / `助手：xxx`），
 * 因此桌面端已经积累的 memory.md 可以直接拷到设备 `files/agent/memory.md` 继续用。
 */
class MemoryFileStore(dir: File) : MemoryBackend {

    private val file = File(dir, "memory.md")
    private val lock = Any()

    override val mode = MemoryMode.STRICT

    override fun payload(): MemoryPayload = MemoryPayload(system = read())

    override fun append(role: String, text: String) {
        if (text.isBlank()) return
        val stamp = SimpleDateFormat(STAMP, Locale.getDefault()).format(Date())
        val who = if (role == "user") "用户" else "助手"
        synchronized(lock) {
            file.parentFile?.mkdirs()
            // 极端情况下（没走过 payload 就先追加）也要带上出厂设定，避免人设丢失
            if (!file.exists()) file.writeText(DEFAULT_TEXT, Charsets.UTF_8)
            file.appendText("- [$stamp] $who：$text\n", Charsets.UTF_8)
        }
    }

    override fun clear() {
        synchronized(lock) { file.delete() }
    }

    /** 只读文件长度，不读内容：避免界面调用时触发一次全量 IO。 */
    override fun describe(): String {
        val bytes = synchronized(lock) { if (file.exists()) file.length() else 0L }
        return "memory.md $bytes 字节（全量注入，不压缩）"
    }

    /** 严格版没有窗口/摘要，占用就是文件真实大小。 */
    override fun sizeBytes(): Long =
        synchronized(lock) { if (file.exists()) file.length() else 0L }

    /** 解析 memory.md 里“## 对话流水”之后的行：`- [MM-dd HH:mm] 用户：……`。 */
    override fun history(): List<ChatTurn> = synchronized(lock) {
        // 走 read() 而不是直接 readText：进打字界面时也要把旧版出厂设定迁移掉
        val text = read()
        val body = text.substringAfter(SECTION_TAIL, text)
        body.lineSequence()
            .mapNotNull { line ->
                val m = HISTORY_LINE.matchEntire(line.trim()) ?: return@mapNotNull null
                val role = if (m.groupValues[1] == "用户") "user" else "assistant"
                ChatTurn(role, m.groupValues[2], 0L)
            }
            .toList()
    }

    /** 取“## 出厂设定”到“## 对话流水”之间的正文；HTML 注释（版本标记）不展示。 */
    override fun preamble(): String = synchronized(lock) {
        val text = read()
        val head = text.indexOf(SECTION_HEAD)
        if (head < 0) return@synchronized ""
        val bodyStart = text.indexOf('\n', head).let { if (it < 0) text.length else it + 1 }
        val tail = text.indexOf(SECTION_TAIL)
        val bodyEnd = if (tail > bodyStart) tail else text.length
        text.substring(bodyStart, bodyEnd)
            .lineSequence()
            .filterNot { it.trim().startsWith("<!--") }
            .joinToString("\n")
            .trim()
    }

    /** 严格版不做任何压缩：这里刻意留空。 */
    override suspend fun compactIfNeeded(
        complete: suspend (system: String, user: String, maxTokens: Int) -> String?,
        summarySystem: String,
    ) = Unit

    /** 文件不存在时按“出厂设定”建一份；之后完全由用户与对话共同演化。 */
    private fun read(): String = synchronized(lock) {
        if (!file.exists()) {
            file.parentFile?.mkdirs()
            file.writeText(DEFAULT_TEXT, Charsets.UTF_8)
        }
        val text = file.readText(Charsets.UTF_8)
        // 出厂设定是随版本升级的：旧设备的 memory.md 里冻着旧提示词，不迁移就会一直按老规则回答。
        // 带标记的（用户手动改过、或已是新版）不动，对话流水永远原样保留。
        if (text.contains(PROMPT_MARK)) return@synchronized text
        val migrated = migratePrompt(text)
        runCatching { file.writeText(migrated, Charsets.UTF_8) }
        migrated
    }

    /** 把“出厂设定”整段换成新版；找不到段落结构就把新设定补在最前面，原文不动。 */
    private fun migratePrompt(text: String): String {
        val head = text.indexOf(SECTION_HEAD)
        val tail = text.indexOf(SECTION_TAIL)
        return if (head >= 0 && tail > head) {
            text.substring(0, head) + PROMPT_SECTION + text.substring(tail)
        } else {
            PROMPT_SECTION + "\n" + text
        }
    }

    private companion object {
        const val STAMP = "MM-dd HH:mm"
        const val SECTION_HEAD = "## 出厂设定"
        const val SECTION_TAIL = "## 对话流水"

        /** memory.md 的对话行：`- [12-09 21:13] 用户：内容`。 */
        val HISTORY_LINE = Regex("""^- \[[^\]]+\] (用户|助手)：(.*)$""")

        /** 标记在 → 这段提示词已经是当前版本（或被用户手动改过），不再覆盖。 */
        val PROMPT_MARK = "<!-- prompt:v${AgentPrompt.VERSION} -->"

        val PROMPT_SECTION =
            "## 出厂设定（唯一提示词，可直接编辑）\n" +
                "$PROMPT_MARK\n" +
                AgentPrompt.BASE + "\n\n"

        val DEFAULT_TEXT = "# 记忆\n\n" + PROMPT_SECTION + SECTION_TAIL + "\n\n"
    }
}
