package com.swarmflow.voiceagent

import com.swarmflow.voiceagent.memory.MemoryStore
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class MemoryStoreTest {

    private fun tempDir(): File =
        File(System.getProperty("java.io.tmpdir"), "memory-test-" + System.nanoTime())

    @Test
    fun `只保留最近若干条原文`() {
        val dir = tempDir()
        val store = MemoryStore(dir)
        repeat(10) { index ->
            store.append("user", "u$index")
            store.append("assistant", "a$index")
        }

        assertEquals(20, store.all().size)
        assertEquals(12, store.recent().size)
        assertEquals("a9", store.recent().last().text)
        dir.deleteRecursively()
    }

    @Test
    fun `达到阈值才需要摘要`() {
        val dir = tempDir()
        val store = MemoryStore(dir)
        repeat(5) { store.append("user", "u$it") }
        assertTrue(!store.shouldSummarize())

        repeat(15) { store.append("user", "u$it") }
        assertTrue(store.shouldSummarize())
        dir.deleteRecursively()
    }

    @Test
    fun `摘要提交后裁掉旧原文并写入摘要`() {
        val dir = tempDir()
        val store = MemoryStore(dir)
        repeat(10) { index ->
            store.append("user", "u$index")
            store.append("assistant", "a$index")
        }

        val older = store.peekOldTurns(keepLast = 4)
        assertEquals(16, older.size)
        // 只 peek 不提交时原文保持不变
        assertEquals(20, store.all().size)

        store.commitSummary("用户偏好简洁回答", keepLast = 4)
        assertEquals(4, store.all().size)
        assertEquals("用户偏好简洁回答", store.summary())
        dir.deleteRecursively()
    }

    @Test
    fun `损坏的行被忽略`() {
        val dir = tempDir()
        dir.mkdirs()
        File(dir, "memory.jsonl").writeText("{不是 json}\n" + "{\"role\":\"user\",\"text\":\"你好\",\"ts\":1}\n")

        val store = MemoryStore(dir)
        assertEquals(1, store.all().size)
        assertEquals("你好", store.all().first().text)
        dir.deleteRecursively()
    }
}
