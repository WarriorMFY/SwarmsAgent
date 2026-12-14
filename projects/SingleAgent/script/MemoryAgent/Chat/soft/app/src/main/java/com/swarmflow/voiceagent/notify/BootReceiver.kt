package com.swarmflow.voiceagent.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import com.swarmflow.voiceagent.data.SettingsStore

/**
 * 开机 / 覆盖安装后把闹钟链重新接上。
 *
 * 为什么需要：AlarmManager 的待触发闹钟在「重启手机」和「覆盖安装」之后都会丢，
 * 而这条链又只在应用进程活着时才排（AgentLoop 初始化、改设置、上一次成功到点）。
 * 没有这个接收器，一旦重启，提醒就再也不来，直到用户手动打开应用——
 * 正是「被杀掉 / 重启后不提醒」的主因之一。
 *
 * 这里只重排、不联网、不碰界面，尽量在 onReceive 的短窗口里干完。
 * 开关关着就什么都不做，绝不擅自把已关掉的提醒又拉起来。
 */
class BootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action ?: return
        if (action !in RELEVANT) return
        val app = context.applicationContext
        val enabled = runCatching { SettingsStore(app).value.proactiveEnabled }.getOrDefault(false)
        if (!enabled) {
            Log.i(TAG, "开机/更新后跳过：提醒开关关着（$action）")
            return
        }
        ProactiveAlarm.scheduleNext(app)
        Log.i(TAG, "开机/更新后已重排闹钟链（$action）")
    }

    private companion object {
        const val TAG = "BootReceiver"

        // QUICKBOOT 是部分厂商（HTC/一些国产 ROM）的“快速开机”广播，一并接住
        val RELEVANT = setOf(
            Intent.ACTION_BOOT_COMPLETED,
            Intent.ACTION_MY_PACKAGE_REPLACED,
            "android.intent.action.QUICKBOOT_POWERON",
            "com.htc.intent.action.QUICKBOOT_POWERON",
        )
    }
}
