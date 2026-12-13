package com.swarmflow.voiceagent.data

import android.content.Context
import java.time.LocalDateTime

/**
 * 主动提醒的「这个插槽已经处理过」标记。
 *
 * 一天有多个插槽（每个整点一个），不能再用“今天处理过了”一刀切：按插槽记，
 * 闹钟和轮询同时敲门、或者同一次的重试，只有第一个能进去。
 *
 * 单独一个 SharedPreferences，理由同 [com.swarmflow.voiceagent.memory.MemoryModeStore]：
 * 这是运行状态，不该混进用户可见的 AgentSettings。
 */
class PokeStore(context: Context) {

    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    /** 刚处理完的插槽（形如 2026-12-14T10:00）：同一插槽重复触发靠它挡住。 */
    fun lastSlot(): String = prefs.getString(KEY_SLOT, "").orEmpty()

    /** 这个插槽跑完了（静默也算）：同一个插槽不会被问两遍。 */
    fun markHandled(slot: LocalDateTime) {
        prefs.edit().putString(KEY_SLOT, slot.toString()).apply()
    }

    private companion object {
        const val PREFS = "proactive_clock"
        const val KEY_SLOT = "last_slot"
    }
}
