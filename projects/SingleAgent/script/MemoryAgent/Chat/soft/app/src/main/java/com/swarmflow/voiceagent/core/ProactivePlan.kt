package com.swarmflow.voiceagent.core

import java.time.Duration
import java.time.LocalDateTime
import java.time.LocalTime

/**
 * 主动提醒的时间账：时点、宽限窗、"今天已到的时点 / 下一个时点"。
 *
 * 抽出来是因为有两处要用它：应用进程内的轮询（亮屏时兜底），
 * 和系统闹钟（锁屏深睡时唯一能穿透的方式）。两处必须共用同一套时点，
 * 否则会出现"闹钟和轮询各发一条"。
 */
object ProactivePlan {

    /** 每天的时点：只改这一行，一天几个点就写几个。 */
    val POKE_POINTS = listOf(LocalTime.of(9, 30))

    /** 宽限窗：过了时点两小时还没发出去，就认这一天错过了，不追。 */
    val GRACE: Duration = Duration.ofHours(2)

    /** 今天已经过去、且离现在最近的那个时点；还没到就返回 null。 */
    fun due(now: LocalDateTime = LocalDateTime.now()): LocalDateTime? = POKE_POINTS
        .map { LocalDateTime.of(now.toLocalDate(), it) }
        .filter { !it.isAfter(now) }
        .maxOrNull()

    /** 下一个还没到的时点（过了今天的点就自动落到明天）。 */
    fun next(now: LocalDateTime = LocalDateTime.now()): LocalDateTime? = POKE_POINTS
        .map { point ->
            LocalDateTime.of(now.toLocalDate(), point)
                .let { if (it.isAfter(now)) it else it.plusDays(1) }
        }
        .minOrNull()
}
