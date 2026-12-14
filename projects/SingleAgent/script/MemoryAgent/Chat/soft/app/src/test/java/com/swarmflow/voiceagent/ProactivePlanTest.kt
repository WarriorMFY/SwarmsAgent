package com.swarmflow.voiceagent

import com.swarmflow.voiceagent.core.ProactivePlan
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Duration
import java.time.LocalDateTime

/**
 * 定时脚本的「到点」逻辑：只验时间账（插槽 / 下一个点 / 宽限窗），不碰发什么消息。
 *
 * 对应真机上「早 9 点到晚 11 点每个整点一次」的调度契约。
 */
class ProactivePlanTest {

    private fun at(h: Int, m: Int) = LocalDateTime.of(2026, 12, 14, h, m)

    // ---- next()：下一个还没到的插槽 ----

    @Test
    fun `早上九点前_下一个点是当天九点`() = assertEquals(at(9, 0), ProactivePlan.next(at(7, 30)))

    @Test
    fun `半点时_下一个点是最近的整点`() = assertEquals(at(11, 0), ProactivePlan.next(at(10, 21)))

    @Test
    fun `正好卡在整点_下一个是再下一个整点`() = assertEquals(at(15, 0), ProactivePlan.next(at(14, 0)))

    @Test
    fun `晚十一点后_滚到次日九点`() = assertEquals(at(9, 0).plusDays(1), ProactivePlan.next(at(23, 30)))

    // ---- due()：已经过去、离现在最近的插槽 ----

    @Test
    fun `九点前_没有已到的插槽`() = assertNull(ProactivePlan.due(at(8, 59)))

    @Test
    fun `半点时_最近已过的是上一个整点`() = assertEquals(at(10, 0), ProactivePlan.due(at(10, 21)))

    @Test
    fun `正好卡在整点_该点即视为已到`() = assertEquals(at(14, 0), ProactivePlan.due(at(14, 0)))

    // ---- 宽限窗：过去超过 30 分钟的插槽应判为「错过、不追」 ----

    @Test
    fun `到点后二十分钟_仍在宽限窗内`() {
        val now = at(10, 20)
        val due = ProactivePlan.due(now)!!
        assertTrue(Duration.between(due, now) <= ProactivePlan.GRACE)
    }

    @Test
    fun `到点后四十分钟_超出宽限窗_不再追发`() {
        val now = at(10, 40)
        val due = ProactivePlan.due(now)!!
        assertTrue(Duration.between(due, now) > ProactivePlan.GRACE)
    }

    @Test
    fun `宽限窗必须小于插槽间隔`() {
        val gapHours = 1L
        assertTrue(ProactivePlan.GRACE.toHours() < gapHours)
    }
}
