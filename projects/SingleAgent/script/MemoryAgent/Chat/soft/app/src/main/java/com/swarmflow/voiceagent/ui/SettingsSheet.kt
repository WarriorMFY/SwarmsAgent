package com.swarmflow.voiceagent.ui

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
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import com.swarmflow.voiceagent.data.AgentSettings
import com.swarmflow.voiceagent.voice.VoicePreset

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
    var reveal by remember { mutableStateOf(false) }

    // 试听和保存用的是同一份值，避免“试听听到 1.3x，保存下来还是 1.0x”
    fun collect() = AgentSettings(
        baseUrl = baseUrl.trim(),
        model = model.trim(),
        apiKey = apiKey.trim(),
        speechRate = rate,
        voiceIndex = voice.ordinal,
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
