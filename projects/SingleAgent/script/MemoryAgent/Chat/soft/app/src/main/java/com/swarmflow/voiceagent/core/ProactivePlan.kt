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

    /**
     * 每天的插槽：早上 9 点到晚上 11 点，每个整点一个。
     *
     * 这一行就是“主动介入的频率”：改区间就改频率，点的个数 = 一天最多问模型几次。
     * 调度是链式的：一次只排最近的一个，响过之后再排下一个，所以不需要给每个插槽占一个系统闹钟位。
     */
    val POKE_POINTS: List<LocalTime> = (9..23).map { LocalTime.of(it, 0) }

    /**
     * 宽限窗：插槽过去半小时还没发出去，就认这个插槽错过了，不追。
     *
     * 必须小于插槽间隔（一小时），否则上一个插槽的话会串到下一个整点去说。
     */
    val GRACE: Duration = Duration.ofMinutes(30)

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
