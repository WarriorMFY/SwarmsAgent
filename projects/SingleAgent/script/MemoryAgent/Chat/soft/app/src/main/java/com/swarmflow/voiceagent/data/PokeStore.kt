package com.swarmflow.voiceagent.data

import android.content.Context
import java.time.LocalDate

/**
 * 主动提醒的「今天已经处理过」标记。
 *
 * 时钟改成墙钟轮询后，同一天里每分钟都会检查一次是否到点，靠这一个日期保证
 * 一天只真正触发一次——进程中途重启也不会把当天那次补第二遍。
 *
 * 单独一个 SharedPreferences，理由同 [com.swarmflow.voiceagent.memory.MemoryModeStore]：
 * 这是运行状态，不该混进用户可见的 AgentSettings。
 */
class PokeStore(context: Context) {

    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun lastDay(): LocalDate? = prefs.getString(KEY_DAY, null)?.let { raw ->
        runCatching { LocalDate.parse(raw) }.getOrNull()
    }

    /** 今天已经发过的那句话：同一天再触发时用它去重。 */
    fun lastText(): String = prefs.getString(KEY_TEXT, "").orEmpty()

    fun markDay(day: LocalDate) {
        prefs.edit().putString(KEY_DAY, day.toString()).apply()
    }

    /** 真的发出去了：同时记下发的内容，供同一天去重用。 */
    fun markSent(day: LocalDate, text: String) {
        prefs.edit()
            .putString(KEY_DAY, day.toString())
            .putString(KEY_TEXT, text)
            .apply()
    }

    private companion object {
        const val PREFS = "proactive_clock"
        const val KEY_DAY = "last_day"
        const val KEY_TEXT = "last_text"
    }
}
