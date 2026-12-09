package com.swarmflow.voiceagent.ui

import android.Manifest
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.swarmflow.voiceagent.core.AgentLoop
import com.swarmflow.voiceagent.core.AgentState

/**
 * 主界面：一个按钮 + 一行状态 + 最多四行回显。
 * 纯语音零视觉反馈会让人以为卡死，所以保留最小文字回显，其余一概不放。
 */
@Composable
fun VoiceScreen(loop: AgentLoop) {
    val ui by loop.ui.collectAsStateWithLifecycle()
    val settings by loop.settings.collectAsStateWithLifecycle()
    var showSettings by remember { mutableStateOf(false) }

    val micPermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) loop.start() else loop.reportPermissionDenied()
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .safeDrawingPadding()
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(horizontal = 32.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            Text(
                text = ui.status,
                style = MaterialTheme.typography.titleMedium,
                textAlign = TextAlign.Center,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )

            if (ui.heard.isNotBlank() && ui.state != AgentState.IDLE) {
                Spacer(Modifier.height(10.dp))
                Text(
                    text = "「${ui.heard}」",
                    style = MaterialTheme.typography.bodyMedium,
                    textAlign = TextAlign.Center,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }

            Spacer(Modifier.height(36.dp))

            StartPauseButton(
                state = ui.state,
                onClick = {
                    when (ui.state) {
                        AgentState.IDLE, AgentState.ERROR -> {
                            if (loop.hasMicPermission()) {
                                loop.start()
                            } else {
                                micPermission.launch(Manifest.permission.RECORD_AUDIO)
                            }
                        }

                        else -> loop.pause()
                    }
                },
            )

            Spacer(Modifier.height(36.dp))

            if (ui.answer.isNotBlank()) {
                Text(
                    text = ui.answer,
                    style = MaterialTheme.typography.bodyMedium,
                    textAlign = TextAlign.Center,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 4,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.heightIn(max = 108.dp),
                )
            }
        }

        if (ui.state == AgentState.IDLE) {
            IconButton(
                onClick = { showSettings = true },
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(8.dp),
            ) {
                Icon(
                    imageVector = Icons.Filled.Settings,
                    contentDescription = "设置",
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }

    if (showSettings) {
        SettingsSheet(
            initial = settings,
            encrypted = loop.isKeyEncrypted(),
            onDismiss = { showSettings = false },
            // 试听只推给引擎，不落盘；用户真选了再点保存
            onPreview = { loop.previewVoice(it) },
            onSave = {
                loop.updateSettings(it)
                showSettings = false
            },
        )
    }
}

@Composable
private fun StartPauseButton(state: AgentState, onClick: () -> Unit) {
    val running = state != AgentState.IDLE && state != AgentState.ERROR

    val target = when (state) {
        AgentState.IDLE -> MaterialTheme.colorScheme.primary
        AgentState.ERROR -> MaterialTheme.colorScheme.error
        AgentState.LISTENING -> Color(0xFF2E7D32)
        AgentState.THINKING -> Color(0xFFF9A825)
        AgentState.SPEAKING -> Color(0xFF1565C0)
    }
    val color by animateColorAsState(targetValue = target, label = "buttonColor")

    val breath = rememberInfiniteTransition(label = "breath")
    val scale by breath.animateFloat(
        initialValue = if (state == AgentState.THINKING) 0.97f else 1f,
        targetValue = if (state == AgentState.THINKING) 1.03f else 1f,
        animationSpec = infiniteRepeatable(tween(700), RepeatMode.Reverse),
        label = "buttonScale",
    )

    Box(
        modifier = Modifier
            .size(160.dp)
            .scale(scale)
            .clip(CircleShape)
            .background(color)
            .clickable(role = Role.Button, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = if (running) "暂停" else "开始",
            style = MaterialTheme.typography.headlineSmall,
            color = Color.White,
        )
    }
}
