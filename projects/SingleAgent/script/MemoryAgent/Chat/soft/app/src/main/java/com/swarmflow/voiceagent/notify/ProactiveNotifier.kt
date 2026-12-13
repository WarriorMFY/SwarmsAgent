package com.swarmflow.voiceagent.notify

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.swarmflow.voiceagent.MainActivity
import com.swarmflow.voiceagent.R

/**
 * 主动提醒的系统通知。
 *
 * 一条提醒要同时做到三件事：锁屏上看得到内容、屏幕会亮、有声音。
 * 分别对应：
 * 1. 可见性：渠道和通知都标 PUBLIC，且不能是静音渠道（静音会被 ROM 当成“静默通知”直接藏起来）；
 * 2. 亮屏 + 盖在锁屏上：给通知挂全屏意图（系统据此点亮屏幕并把 [PokeAlertActivity] 盖到锁屏上），
 *    另外自己再 startActivity 兜一次；两条路都留着，是因为拿不到全屏权限时只剩横幅，
 *    自己起卡片至少还有机会（其它 ROM 可能直接放行）。
 * 3. 声音：渠道静音，自己播 [com.swarmflow.voiceagent.voice.Chime]，否则会响两声。
 */
object ProactiveNotifier {

    /**
     * 渠道 id。
     *
     * 为什么又换：渠道建完声音就不可改（往老渠道里塞 sound 会被系统忽略），
     * 所以每次改声音策略都得开一个新 id；`proactive4` 那段实验给渠道塞过声音，必须避开。
     */
    private const val CHANNEL = "proactive5"
    private const val ID = 1001

    /** 发一条提醒通知；没拿到通知权限就安静跳过，不影响消息本身已经落屏。 */
    fun post(context: Context, text: String, fullScreen: Boolean = true) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return
        }
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        ensureChannel(manager)

        // 点通知直接落到打字页，而不是丢回语音页让用户自己滑
        val intent = Intent(context, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            putExtra(MainActivity.EXTRA_OPEN_CHAT, true)
        }
        val pending = PendingIntent.getActivity(
            context,
            0,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        // 锁屏上"亮屏 + 看得见内容"靠这个：系统会把这一屏直接盖在锁屏上
        val alert = PendingIntent.getActivity(
            context,
            1,
            Intent(context, PokeAlertActivity::class.java).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
                putExtra(PokeAlertActivity.EXTRA_TEXT, text)
            },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        // Android 14 起全屏通知要单独授权。真机 HyperOS 实测：这个开关打开后
        // canUseFullScreenIntent() 返回 true，全屏意图才会真的被系统投递；关着时通知 flags
        // 里会留一个 FSI_REQUESTED_BUT_DENIED，锁屏上只剩横幅、也不亮屏。
        val allowed = canFullScreen(context)
        if (fullScreen && !allowed) Log.w(TAG, "没有全屏通知权限：锁屏上只会是一条横幅，不会亮屏")

        val notification = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle("重要事宜提醒")
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setContentIntent(pending)
            .apply { if (fullScreen) setFullScreenIntent(alert, true) }
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .build()
        // 先清掉旧的同 id 通知：留着的话系统会把这次当成“更新已有通知”，
        // 只改内容、不再触发全屏卡片（实测：上一轮没点掉的提醒，会让下一轮看不到卡片）
        runCatching { manager.cancel(ID) }
        runCatching { manager.notify(ID, notification) }
        Log.i(TAG, "通知已发：fullScreen=$fullScreen allowed=$allowed")
        // 有全屏权限时系统已经自己把卡片拉起来了，这一下会被后台启动限制挡回来（BAL_BLOCK 102），
        // 属预期噪音；没权限时它才是唯一的机会，所以照旧调。
        if (fullScreen) showCard(context, text)
    }

    /**
     * 不走通知，直接把卡片拉起来。
     *
     * 只是兜底：拿到全屏权限后系统自己就会拉起卡片，这一下反而会被后台启动限制挡回来
     * （ActivityTaskManager: BAL_BLOCK result code=102，系统默默丢弃）。没权限时它才有意义——
     * 其它 ROM 可能直接放行，小米上则要用户在权限页里给「后台弹出界面」。
     * 卡片的 singleInstance + CLEAR_TOP 保证两条路同时通也只落一屏。
     */
    fun showCard(context: Context, text: String): Boolean = runCatching {
        context.startActivity(
            Intent(context, PokeAlertActivity::class.java).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
                putExtra(PokeAlertActivity.EXTRA_TEXT, text)
            },
        )
        Log.i(TAG, "直接拉起卡片：已请求")
        true
    }.getOrElse {
        Log.w(TAG, "直接拉起卡片失败", it)
        false
    }

    /**
     * 能不能盖在锁屏上「亮屏弹一屏」。
     *
     * Android 14 之前 USE_FULL_SCREEN_INTENT 是安装即授予；14 起只默认给电话/闹钟类应用，
     * 我们这个侧载应用得让用户自己去开关里打开，[openFullScreenSettings] 就是那个入口。
     */
    fun canFullScreen(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < 34) return true
        val manager = context.getSystemService(NotificationManager::class.java) ?: return false
        return runCatching { manager.canUseFullScreenIntent() }.getOrDefault(false)
    }

    /** 跳到系统里本应用的「全屏通知」开关。 */
    fun openFullScreenSettings(context: Context) {
        if (Build.VERSION.SDK_INT < 34) return
        val intent = Intent(
            Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT,
            Uri.parse("package:" + context.packageName),
        ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        runCatching { context.startActivity(intent) }
            .onFailure { Log.w(TAG, "打不开全屏通知设置页", it) }
    }

    /** 进打字页就把通知收掉，避免红点和通知同时挂着。 */
    fun cancel(context: Context) {
        runCatching { context.getSystemService(NotificationManager::class.java)?.cancel(ID) }
    }

    private fun ensureChannel(manager: NotificationManager) {
        if (manager.getNotificationChannel(CHANNEL) != null) return
        val channel = NotificationChannel(
            CHANNEL,
            "重要事宜提醒",
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = "每天固定时点主动提醒之前提过的事"
            // 声音自己播（[com.swarmflow.voiceagent.voice.Chime]）——走 USAGE_ALARM，
            // Android 16/17 后台音频加固对“精确闹钟 + USAGE_ALARM”有明确豁免；
            // 渠道这里保持静音，否则会和那一小声叠成两声。
            setSound(null, null)
            enableVibration(false)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            setShowBadge(true)
        }
        manager.createNotificationChannel(channel)
    }

    private const val TAG = "ProactiveNotifier"
}
