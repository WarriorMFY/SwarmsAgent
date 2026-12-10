package com.swarmflow.voiceagent

import com.swarmflow.voiceagent.memory.MemoryFileStore
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** 严格版：整份 memory.md 当唯一提示词，全量注入、不压缩、不裁剪。 */
class MemoryFileStoreTest {

    private fun tempDir(): File =
        File(System.getProperty("java.io.tmpdir"), "memory-file-test-" + System.nanoTime())

    @Test
    fun `首次调用就建好出厂设定`() {
        val dir = tempDir()
        val store = MemoryFileStore(dir)

        val payload = store.payload()
        val system = payload.system.orEmpty()
        assertTrue(system.startsWith("# 记忆"))
        assertTrue(system.contains("## 出厂设定"))
        // 严格版不返回窗口与摘要：全部内容都在 system 里
        assertTrue(payload.turns.isEmpty())
        assertTrue(payload.summary.isEmpty())
        dir.deleteRecursively()
    }

    @Test
    fun `追加格式与桌面脚本一致`() {
        val dir = tempDir()
        val store = MemoryFileStore(dir)
        store.append("user", "你好")
        store.append("assistant", "你好呀")

        val system = store.payload().system.orEmpty()
        assertTrue(system.contains("用户：你好"))
        assertTrue(system.contains("助手：你好呀"))
        // 追加在出厂设定之后，人设不会因为写对话而丢
        assertTrue(system.indexOf("## 出厂设定") < system.indexOf("用户：你好"))
        dir.deleteRecursively()
    }

    @Test
    fun `两百轮也不压缩不裁剪`() {
        val dir = tempDir()
        val store = MemoryFileStore(dir)
        repeat(200) { store.append("user", "第 $it 条") }

        val payload = store.payload()
        val lines = payload.system.orEmpty().lines().count { it.startsWith("- [") }
        assertEquals(200, lines)
        assertTrue(payload.turns.isEmpty())
        dir.deleteRecursively()
    }
}
