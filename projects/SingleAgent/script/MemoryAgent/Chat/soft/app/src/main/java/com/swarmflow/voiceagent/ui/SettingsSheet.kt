package com.swarmflow.voiceagent.ui

import android.Manifest
import android.app.AlarmManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.swarmflow.voiceagent.BuildConfig
import com.swarmflow.voiceagent.MainActivity
import com.swarmflow.voiceagent.data.AgentSettings
import com.swarmflow.voiceagent.notify.ProactiveNotifier
import com.swarmflow.voiceagent.voice.VoicePreset
import kotlinx.coroutines.delay

/**
 * BYOK 设置页：Base URL / 模型 / API Key / 语速 / 人声。
 * Key 只保存在本机（[encrypted] 为 false 时明确告知是明文）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsSheet(
    initial: AgentSettings,
    encrypted: Boolean,
    voiceCount: Int,
    onDismiss: () -> Unit,
    onPreview: (AgentSettings) -> Unit,
    onSave: (AgentSettings) -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var baseUrl by remember { mutableStateOf(initial.baseUrl) }
    var model by remember { mutableStateOf(initial.model) }
    var apiKey by remember { mutableStateOf(initial.apiKey) }
    var rate by remember { mutableStateOf(initial.speechRate) }
    var voice by remember { mutableStateOf(VoicePreset.of(initial.voiceIndex)) }
    var proactive by remember { mutableStateOf(initial.proactiveEnabled) }
    var reveal by remember { mutableStateOf(false) }

    // 试听和保存用的是同一份值，避免“试听听到 1.3x，保存下来还是 1.0x”
    fun collect() = AgentSettings(
        baseUrl = baseUrl.trim(),
        model = model.trim(),
        apiKey = apiKey.trim(),
        speechRate = rate,
        voiceIndex = voice.ordinal,
        proactiveEnabled = proactive,
    )

    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 24.dp)
                .padding(bottom = 32.dp)
        ) {
            Text(text = "设置", style = MaterialTheme.typography.titleLarge)
            Spacer(Modifier.height(6.dp))
            Text(
                text = if (encrypted) {
                    "API Key 加密保存在本机，仅限自用"
                } else {
                    "警告：本机加密存储不可用，Key 将以明文保存，仅限自用"
                },
                style = MaterialTheme.typography.bodySmall,
                color = if (encrypted) {
                    MaterialTheme.colorScheme.onSurfaceVariant
                } else {
                    MaterialTheme.colorScheme.error
                },
            )

            Spacer(Modifier.height(16.dp))
            OutlinedTextField(
                value = baseUrl,
                onValueChange = { baseUrl = it },
                label = { Text("Base URL") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                modifier = Modifier.fillMaxWidth(),
            )

            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                value = model,
                onValueChange = { model = it },
                label = { Text("模型") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )

            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                value = apiKey,
                onValueChange = { apiKey = it },
                label = { Text("API Key") },
                singleLine = true,
                visualTransformation = if (reveal) {
                    VisualTransformation.None
                } else {
                    PasswordVisualTransformation()
                },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                trailingIcon = {
                    TextButton(onClick = { reveal = !reveal }) {
                        Text(if (reveal) "隐藏" else "显示")
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            )

            Spacer(Modifier.height(20.dp))
            Text(
                text = "语速 " + String.format("%.1f", rate) + "x",
                style = MaterialTheme.typography.bodyMedium,
            )
            Slider(
                value = rate,
                onValueChange = { rate = it },
                valueRange = 0.6f..1.4f,
                steps = 7,
            )

            Spacer(Modifier.height(12.dp))
            VoicePicker(
                selected = voice,
                voices = VoicePreset.entries.take(voiceCount.coerceIn(0, VoicePreset.entries.size)),
                onSelect = { voice = it },
                onPreview = { onPreview(collect()) },
            )

            Spacer(Modifier.height(12.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(text = "重要事宜提醒", style = MaterialTheme.typography.bodyMedium)
                    Text(
                        text = "早 9 点到晚 11 点，每个整点看一次：有值得说的才发，没有就静默",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Switch(checked = proactive, onCheckedChange = { proactive = it })
            }

            ReminderPermissions()

            Spacer(Modifier.height(12.dp))
            Button(
                onClick = { onSave(collect()) },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("保存")
            }
            TextButton(onClick = onDismiss, modifier = Modifier.fillMaxWidth()) {
                Text("取消")
            }
        }
    }
}

/**
 * 锁屏提醒能不能生效，取决于三个系统开关。
 *
 * 侧载应用最坑的是「全屏通知」：Android 14 起默认不给，没它的话闹钟到点只会在
 * 通知栏冒一下横幅，锁屏不亮屏、不弹卡片——这正是之前“锁屏看不到”的真正原因。
 */
@Composable
private fun ReminderPermissions() {
    val context = LocalContext.current
    // 从系统设置页回来时界面不会自然重组，隔一会儿重新问一次
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(1_500)
            tick++
        }
    }
    val notified = remember(tick) {
        Build.VERSION.SDK_INT < 33 ||
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
    }
    val fullScreen = remember(tick) { ProactiveNotifier.canFullScreen(context) }
    val exact = remember(tick) {
        Build.VERSION.SDK_INT < 31 ||
            context.getSystemService(AlarmManager::class.java)?.canScheduleExactAlarms() != false
    }
    val ignoringBattery = remember(tick) {
        Build.VERSION.SDK_INT < 23 ||
            (context.getSystemService(Context.POWER_SERVICE) as? PowerManager)
                ?.isIgnoringBatteryOptimizations(context.packageName) == true
    }
    val notifyLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { tick++ }

    Spacer(Modifier.height(10.dp))
    PermissionRow(
        name = "通知权限",
        hint = "没给就只会在应用内亮红点",
        ok = notified,
        onFix = {
            if (Build.VERSION.SDK_INT >= 33) {
                notifyLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            } else {
                openAppNotificationSettings(context)
            }
        },
    )
    PermissionRow(
        name = "锁屏全屏提醒",
        hint = "关上则锁屏不亮屏、只弹横幅",
        ok = fullScreen,
        onFix = { ProactiveNotifier.openFullScreenSettings(context) },
    )
    // 下面两项抓不到状态，只能给人指路：不同 ROM 把“锁屏能不能看到”藏在不同地方
    GuideRow(
        name = "锁屏显示通知",
        hint = "有的 ROM 默认把第三方应用的通知藏在锁屏外，顺带看看通知音开没开",
        action = "去设置",
        onClick = { openAppNotificationSettings(context) },
    )
    if (miuiPermissionsPage(context)) {
        GuideRow(
            name = "后台弹出界面 / 自启动",
            hint = "小米/红米在这里开「后台弹出界面」和「自启动」：不给的话上滑杀后台后很难再被唤醒",
            action = "去设置",
            onClick = { openMiuiPermissions(context) },
        )
    }
    PermissionRow(
        name = "忽略电池优化",
        hint = "被系统深度休眠冻结时到点可能不醒，建议允许后台活动",
        ok = ignoringBattery,
        onFix = {
            val intent = Intent(
                Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                Uri.parse("package:" + context.packageName),
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            // 个别 ROM 不认带 package 的直达页，退到系统电池优化总列表
            runCatching { context.startActivity(intent) }
                .onFailure {
                    runCatching {
                        context.startActivity(
                            Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
                                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                        )
                    }
                }
        },
    )
    PermissionRow(
        name = "精确闹钟",
        hint = "关上则到点时间可能偏几分钟",
        ok = exact,
        onFix = {
            val intent = Intent(
                Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                Uri.parse("package:" + context.packageName),
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            runCatching { context.startActivity(intent) }
        },
    )
    if (BuildConfig.DEBUG) {
        TextButton(
            onClick = {
                // 15 秒后由系统闹钟跑一次，此时请按电源键灭屏。
                // 必须带上文本：不带文本就会走真实模型，模型多半判成 Silent，到点后什么都不发生
                context.startActivity(
                    Intent(context, MainActivity::class.java).apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                        putExtra(MainActivity.EXTRA_ALARM, "15")
                        putExtra(MainActivity.EXTRA_ALARM_TEXT, "锁屏测试：亮了、响了、没解锁，就算对。")
                    },
                )
                Toast.makeText(context, "15 秒后到点，现在按电源键灭屏", Toast.LENGTH_LONG).show()
            },
        ) {
            Text("15 秒后试一条（先灭屏）")
        }
    }
}

@Composable
private fun PermissionRow(name: String, hint: String, ok: Boolean, onFix: () -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(text = name, style = MaterialTheme.typography.bodyMedium)
            Text(
                text = if (ok) "已开启" else hint,
                style = MaterialTheme.typography.bodySmall,
                color = if (ok) {
                    MaterialTheme.colorScheme.onSurfaceVariant
                } else {
                    MaterialTheme.colorScheme.error
                },
            )
        }
        if (!ok) TextButton(onClick = onFix) { Text("去开启") }
    }
}

private fun openAppNotificationSettings(context: Context) {
    val intent = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
        .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    runCatching { context.startActivity(intent) }
}

/** 小米/红米才有「后台弹出界面」这个开关，其他 ROM 上不显摆这一行。 */
private fun miuiPermissionsPage(context: Context): Boolean = runCatching {
    Intent("miui.intent.action.APP_PERM_EDITOR").resolveActivity(context.packageManager) != null
}.getOrDefault(false)

private fun openMiuiPermissions(context: Context) {
    val intent = Intent("miui.intent.action.APP_PERM_EDITOR").apply {
        putExtra("extra_pkgname", context.packageName)
        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    }
    runCatching { context.startActivity(intent) }
        .onFailure { openAppNotificationSettings(context) }
}

@Composable
private fun GuideRow(name: String, hint: String, action: String, onClick: () -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(text = name, style = MaterialTheme.typography.bodyMedium)
            Text(
                text = hint,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        TextButton(onClick = onClick) { Text(action) }
    }
}

/**
 * 人声区域：模型支持多个音色时给一排选项，只有一个时只留试听。
 *
 * MeloTTS 是单说话人模型（voiceCount = 1），继续摆 5 个按钮会让人觉得点了没反应。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun VoicePicker(
    selected: VoicePreset,
    voices: List<VoicePreset>,
    onSelect: (VoicePreset) -> Unit,
    onPreview: () -> Unit,
) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(
            text = if (voices.size > 1) "人声更换" else "人声试听",
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.weight(1f),
        )
        TextButton(onClick = onPreview) { Text("试听") }
    }
    if (voices.size > 1) {
        Text(
            text = selected.hint,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(8.dp))
        FlowRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            voices.forEach { preset ->
                FilterChip(
                    selected = preset == selected,
                    onClick = { onSelect(preset) },
                    label = { Text(preset.label) },
                )
            }
        }
    }
}
