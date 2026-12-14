package com.swarmflow.voiceagent.notify

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.util.Log
import com.swarmflow.voiceagent.MainActivity
import com.swarmflow.voiceagent.core.ProactivePlan
import java.time.LocalDateTime
import java.time.ZoneId

/**
 * 用系统闹钟托住「每天固定时点」这件事。
 *
 * 为什么必须用闹钟：屏幕一灭，应用进程就会被系统冻结（cached app freezer），
 * 进程内的协程时钟直接停摆——实测关屏 10 分钟里一次心跳都没有。
 * 只有 `setAndAllowWhileIdle` 能让系统在深睡里把应用唤醒一会儿，
 * 并允许它短暂联网，够一次 LLM 请求。
 *
 * 选 `setAndAllowWhileIdle` 而不是精确版：不需要「精确闹钟」权限，
 * 代价是可能晚几分钟——对每天一条的提醒完全够用。
 */
object ProactiveAlarm {

    /** 闹钟在深睡里没发成功时的重试间隔：仍在两小时宽限窗内。 */
    const val RETRY_DELAY_MS = 10 * 60_000L

    fun scheduleNext(context: Context) {
        val next = ProactivePlan.next() ?: return
        // 主闹钟：AlarmClock 优先级最高，系统不会攒着晚投，熄屏也能唤醒
        scheduleAt(context, next)
        // 备份闹钟：同一时点再挂一条独立的普通闹钟（不同请求码）。
        // 单链最怕“唯一那一条被系统单独丢掉就整条断”，多一条冗余抗这个。
        // 两条都到点也没关系——接收器按插槽去重，只会真发一次。
        scheduleAt(context, next, asAlarmClock = false, requestCode = REQUEST_CODE_BACKUP)
    }

    fun scheduleRetry(context: Context, afterMs: Long = RETRY_DELAY_MS) {
        // 重试不走 AlarmClock：别为了补一次而在系统"下一个闹钟"里挂条假闹钟
        scheduleAt(context, LocalDateTime.now().plusSeconds(afterMs / 1000), asAlarmClock = false)
    }

    fun scheduleAt(
        context: Context,
        at: LocalDateTime,
        force: Boolean = false,
        asAlarmClock: Boolean = true,
        debugText: String? = null,
        requestCode: Int = REQUEST_CODE,
    ) {
        val manager = context.getSystemService(AlarmManager::class.java) ?: return
        val triggerAt = at.atZone(ZoneId.systemDefault()).toInstant().toEpochMilli()
        val pending = PendingIntent.getBroadcast(
            context,
            requestCode,
            Intent(context, PokeAlarmReceiver::class.java)
                .putExtra(EXTRA_FORCE, force)
                .putExtra(EXTRA_DEBUG_TEXT, debugText),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        runCatching {
            when {
                // 当成"闹钟"排：系统不能把它攒着晚点投，也会因此把设备唤醒。
                // 这是与普通精确闹钟最大的区别——实测普通精确闹钟在熄屏后会被压到亮屏才投递。
                asAlarmClock && manager.canScheduleExactAlarms() -> {
                    manager.setAlarmClock(
                        AlarmManager.AlarmClockInfo(triggerAt, showApp(context)),
                        pending,
                    )
                    Log.i(TAG, "闹钟（AlarmClock）已排：$at")
                }

                manager.canScheduleExactAlarms() -> {
                    manager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pending)
                    Log.i(TAG, "系统闹钟（精确）已排：$at")
                }

                else -> {
                    manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pending)
                    Log.i(TAG, "系统闹钟（非精确）已排：$at（未拿到精确闹钟权限，可能晚几分钟）")
                }
            }
        }.onFailure { Log.w(TAG, "排闹钟失败", it) }
    }

    /** 系统"下一个闹钟"那块展示用：点它打开应用。 */
    private fun showApp(context: Context): PendingIntent = PendingIntent.getActivity(
        context,
        REQUEST_CODE_SHOW,
        Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    fun cancel(context: Context) {
        val manager = context.getSystemService(AlarmManager::class.java) ?: return
        // 主链和备份两条都要收，只关一条会留下备份闹钟继续到点
        for (code in intArrayOf(REQUEST_CODE, REQUEST_CODE_BACKUP)) {
            val pending = PendingIntent.getBroadcast(
                context,
                code,
                Intent(context, PokeAlarmReceiver::class.java),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            runCatching { manager.cancel(pending) }
        }
    }

    private const val REQUEST_CODE = 2001
    private const val REQUEST_CODE_SHOW = 2002

    /** 备份闹钟的请求码：与主链同点不同码，互不覆盖。 */
    private const val REQUEST_CODE_BACKUP = 2003

    /** 调试闹钟专用请求码：避免前台兜底重排（主链 2001）把「N 秒后试一条」覆盖掉。 */
    const val REQUEST_CODE_DEBUG = 2011

    /** 仅调试：让闹钟这条路绕过「两小时宽限 / 今天已提醒」直接发一条。 */
    const val EXTRA_FORCE = "force"

    /** 仅调试：给闹钟捎一句固定的话，跳过模型，单独验锁屏上的亮屏/响声/卡片。 */
    const val EXTRA_DEBUG_TEXT = "debug_text"

    private const val TAG = "ProactiveAlarm"
}
