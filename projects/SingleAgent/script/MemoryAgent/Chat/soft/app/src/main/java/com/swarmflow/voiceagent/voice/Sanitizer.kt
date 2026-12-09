package com.swarmflow.voiceagent.voice

/**
 * 播报文本清洗 + 流式切句。
 *
 * TTS 念的文字和屏幕上显示的聊天文字不是一回事：`**加粗**`、`😄`、`| 表格 |`、
 * 代码块这些会被逐字念出来，所以念之前必须先洗一遍；同时为了让"边生成边播"成立，
 * 需要把流式增量按标点切成句子，凑够一句就送 TTS。
 */
object Sanitizer {

    private val FENCE = Regex("```[\\s\\S]*?```")
    private val INLINE_CODE = Regex("`([^`]*)`")
    private val IMAGE = Regex("!\\[[^\\]]*]\\([^)]*\\)")
    private val LINK = Regex("\\[([^\\]]*)]\\([^)]*\\)")
    private val HEADING = Regex("(?m)^\\s{0,3}#{1,6}\\s*")
    private val QUOTE = Regex("(?m)^\\s*>+\\s*")
    private val BULLET = Regex("(?m)^\\s*(?:[-*+•]|\\d+[.、)])\\s+")
    private val TABLE_SEP = Regex("(?m)^\\s*\\|?[\\s:|-]{4,}\\|?\\s*$")
    private val URL = Regex("https?://\\S+")
    private val EMPHASIS = Regex("[*_~]{1,3}")
    private val PIPE = Regex("[|｜]")
    private val SPACES = Regex("[ \\t\\u00A0]+")

    /** 给 TTS 念的版本：去掉所有非口语内容。 */
    fun spoken(raw: String): String = raw
        .replace(FENCE, " ")
        .replace(INLINE_CODE, "\$1")
        .replace(IMAGE, " ")
        .replace(LINK, "\$1")
        .replace(TABLE_SEP, " ")
        .replace(HEADING, " ")
        .replace(QUOTE, " ")
        .replace(BULLET, " ")
        .replace(EMPHASIS, "")
        .replace(URL, " ")
        .replace(PIPE, "、")
        .let(::stripEmoji)
        .replace(SPACES, " ")
        .replace(Regex(" {2,}"), " ")
        .replace(Regex("\\n{2,}"), "\n")
        .trim()

    /** 给屏幕显示的版本：保留表情和换行，只去掉标记符号。 */
    fun display(raw: String): String = raw
        .replace(INLINE_CODE, "\$1")
        .replace(HEADING, "")
        .replace(QUOTE, "")
        .replace(EMPHASIS, "")
        .trim()

    /**
     * 去掉 emoji、变体选择符、零宽连接符。
     *
     * 不用正则：emoji 绝大多数是 UTF-16 代理对，而
     * `[\uD83C-\uD83E][\uDC00-\uDFFF]` 这类字符类在 JVM 正则里匹配不到，
     * 按码点过滤才可靠。
     */
    private fun stripEmoji(input: String): String {
        val out = StringBuilder(input.length)
        var i = 0
        while (i < input.length) {
            val cp = input.codePointAt(i)
            if (!isEmoji(cp)) out.appendCodePoint(cp)
            i += Character.charCount(cp)
        }
        return out.toString()
    }

    private fun isEmoji(cp: Int): Boolean = when (cp) {
        0x200D, 0xFE0E, 0xFE0F, 0x20E3 -> true
        in 0x1F000..0x1FAFF -> true // 各类 emoji、国旗、表情符号主区
        in 0x2190..0x21FF -> true // 左右箭头
        in 0x2300..0x23FF -> true // 技术符号
        in 0x2600..0x27BF -> true // 杂项符号、装饰符号
        in 0x2B00..0x2BFF -> true // 箭头补充、黑白方块
        in 0x3030..0x303D -> true // wavy dash 等
        in 0x3297..0x3299 -> true // 祝/秘/营 方块字
        else -> false
    }
}

/**
 * 增量切句器：喂流式增量，吐出可以立即播报的完整句子。
 *
 * - 遇到 ``` 代码块整体丢弃（念代码没有意义）
 * - 按 。！？!?；; 和换行切句
 * - 单句超过 [maxLen] 字时在最近的逗号处断开，避免一口气念太长
 */
class SpeechText(private val maxLen: Int = 60) {

    private val buffer = StringBuilder()
    private var inFence = false

    fun reset() {
        buffer.setLength(0)
        inFence = false
    }

    fun feed(delta: String): List<String> {
        if (delta.isEmpty()) return emptyList()
        val out = ArrayList<String>()
        val keep = StringBuilder()
        var i = 0
        while (i < delta.length) {
            if (delta.startsWith(FENCE, i)) {
                if (!inFence) {
                    push(keep.toString(), out)
                    keep.setLength(0)
                    inFence = true
                } else {
                    inFence = false
                }
                i += 3
                continue
            }
            if (!inFence) keep.append(delta[i])
            i++
        }
        push(keep.toString(), out)
        return out
    }

    fun flush(): List<String> {
        val rest = buffer.toString()
        buffer.setLength(0)
        val sentence = Sanitizer.spoken(rest).trim()
        return if (sentence.isBlank()) emptyList() else listOf(sentence)
    }

    private fun push(segment: String, out: MutableList<String>) {
        if (segment.isEmpty()) return
        val clean = Sanitizer.spoken(segment)
        if (clean.isNotEmpty()) buffer.append(clean)
        drain(out)
    }

    private fun drain(out: MutableList<String>) {
        while (true) {
            val cut = firstTerminator()
            if (cut >= 0) {
                val sentence = buffer.substring(0, cut + 1)
                buffer.delete(0, cut + 1)
                emit(sentence, out)
                continue
            }
            if (buffer.length > maxLen) {
                val soft = lastSoftBreak()
                val end = if (soft > 8) soft else maxLen
                val sentence = buffer.substring(0, end)
                buffer.delete(0, end)
                emit(sentence, out)
                continue
            }
            return
        }
    }

    /** 取第一个句末标点，保证一次只吐一句、剩下的留给下一段增量。 */
    private fun firstTerminator(): Int {
        for (i in 0 until buffer.length) {
            if (buffer[i] in TERMINATORS) return i
        }
        return -1
    }

    private fun lastSoftBreak(): Int {
        for (i in buffer.length - 1 downTo 8) {
            if (buffer[i] in SOFT_BREAKS) return i + 1
        }
        return -1
    }

    private fun emit(sentence: String, out: MutableList<String>) {
        val text = sentence
            .replace(Regex("\\s+"), " ")
            .trim()
            .trim('，', ',', '、', '：', ':', ' ', '\n')
        if (text.isEmpty()) return
        if (text.none { it.isLetterOrDigit() }) return
        out.add(text)
    }

    private companion object {
        const val FENCE = "```"
        const val TERMINATORS = "。！？!?；;\n"
        const val SOFT_BREAKS = "，,、：: "
    }
}
