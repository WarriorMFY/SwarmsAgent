package com.swarmflow.voiceagent

import com.swarmflow.voiceagent.voice.Sanitizer
import com.swarmflow.voiceagent.voice.SpeechText
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SanitizerTest {

    @Test
    fun `spoken 去掉 Markdown 表情代码块链接`() {
        val raw = """
            **你好**😄
            - 第一点
            ```kotlin
            val a = 1
            ```
            [链接](https://example.com/a)
            | 列1 | 列2 |
            | --- | --- |
        """.trimIndent()

        val text = Sanitizer.spoken(raw)

        assertTrue(text.contains("你好"))
        assertTrue(text.contains("第一点"))
        assertTrue(text.contains("链接"))
        assertFalse(text.contains("*"))
        assertFalse(text.contains("😄"))
        assertFalse(text.contains("```"))
        assertFalse(text.contains("val a = 1"))
        assertFalse(text.contains("https://"))
    }

    @Test
    fun `display 保留表情只去标记`() {
        val text = Sanitizer.display("**重点**😄 后续跟进")
        assertTrue(text.contains("重点"))
        assertTrue(text.contains("😄"))
        assertFalse(text.contains("**"))
    }

    @Test
    fun `按句末标点切句`() {
        val speech = SpeechText()
        val out = speech.feed("今天天气不错。要出去走走吗？") + speech.flush()
        assertEquals(2, out.size)
        assertEquals("今天天气不错。", out[0])
        assertEquals("要出去走走吗？", out[1])
    }

    @Test
    fun `超长无标点句子在逗号处断开`() {
        val speech = SpeechText(maxLen = 20)
        val long = "一".repeat(30) + "，" + "二".repeat(60)
        val out = speech.feed(long)

        // 第一句在逗号处提前断开（虽然超过 maxLen，但比硬切好）
        assertEquals("一".repeat(30), out[0])
        assertFalse(out[0].endsWith("，"))
        // 剩下的没有标点，按 maxLen 硬切
        assertTrue(out.drop(1).all { it.length <= 20 })
        assertTrue(out.size >= 2)
    }

    @Test
    fun `流式代码块整体丢弃`() {
        val speech = SpeechText()
        assertTrue(speech.feed("```kotlin\nval a = 1\n").isEmpty())
        assertTrue(speech.feed("```").isEmpty())
        assertEquals(listOf("好的。"), speech.feed("好的。"))
    }

    @Test
    fun `空增量不抛异常`() {
        val speech = SpeechText()
        assertTrue(speech.feed("").isEmpty())
        assertTrue(speech.flush().isEmpty())
    }
}
