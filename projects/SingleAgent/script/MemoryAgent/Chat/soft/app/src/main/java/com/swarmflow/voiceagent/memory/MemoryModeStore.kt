package com.swarmflow.voiceagent.memory

import android.content.Context
import java.io.File

/**
 * 记忆模式的持久化。单独一个 SharedPreferences 文件，不碰 [com.swarmflow.voiceagent.data.AgentSettings]，
 * 免得把"记忆怎么实现"混进"模型怎么接入"。
 */
class MemoryModeStore(context: Context) {

    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun load(): MemoryMode = MemoryMode.of(prefs.getString(KEY, null))

    fun save(mode: MemoryMode) {
        prefs.edit().putString(KEY, mode.id).apply()
    }

    private companion object {
        const val PREFS = "memory_mode"
        const val KEY = "mode"
    }
}

/** 按模式造后端。两种实现共用同一个目录，切换时各自的数据都还在。 */
object MemoryBackends {
    fun create(mode: MemoryMode, dir: File): MemoryBackend = when (mode) {
        MemoryMode.STRICT -> MemoryFileStore(dir)
        MemoryMode.WINDOW -> WindowMemoryBackend(dir)
    }
}
