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
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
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
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.swarmflow.voiceagent.core.AgentLoop
import com.swarmflow.voiceagent.core.AgentState

/**
 * 语音交互的内容区：一个按钮 + 一行状态 + 最多四行回显。
 *
 * 记忆用量和设置已经上提到 AppTopBar，**这里的顶部不随页面变化**；
 * 本页只负责手势（向右拖 = 切到打字）和中间的内容。
 */
@Composable
fun VoiceScreen(loop: AgentLoop, onOpenChat: () -> Unit = {}) {
    val ui by loop.ui.collectAsStateWithLifecycle()

    val micPermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) loop.start() else loop.reportPermissionDenied()
    }

    // 主区域中间二分之一：从左往右拖，切到文字聊天
    var dragX by remember { mutableStateOf(0f) }
    Box(
        modifier = Modifier
            .fillMaxSize()
            // 米色 → 淡绿的轻微渐变，像纸张受光
            .background(
                Brush.verticalGradient(
                    colors = listOf(Color(0xFFF8F5EC), Color(0xFFEDEFE0)),
                )
            )
            .pointerInput(onOpenChat) {
                var allowed = false
                detectHorizontalDragGestures(
                    onDragStart = { offset ->
                        val quarter = size.height / 4f
                        allowed = offset.y in quarter..(size.height - quarter)
                        dragX = 0f
                    },
                    onHorizontalDrag = { _, amount ->
                        if (allowed) dragX += amount
                    },
                    onDragEnd = {
                        // 拖过屏宽 22% 才算数，避免误触
                        if (allowed && dragX > size.width * 0.22f) onOpenChat()
                        dragX = 0f
                    },
                    onDragCancel = { dragX = 0f },
                )
            }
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

    }
}

@Composable
private fun StartPauseButton(state: AgentState, onClick: () -> Unit) {
    val running = state != AgentState.IDLE && state != AgentState.ERROR

    val target = when (state) {
        AgentState.IDLE -> MaterialTheme.colorScheme.primary
        AgentState.ERROR -> MaterialTheme.colorScheme.error
        // 状态色也统一到森林系：听=活绿、想=暖橙、说=深绿
        AgentState.LISTENING -> Color(0xFF4C7A3E)
        AgentState.THINKING -> Color(0xFFC08A2E)
        AgentState.SPEAKING -> Color(0xFF35502A)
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
            // 柔和投影，让圆按钮从纸面上“浮”起来一点
            .shadow(12.dp, CircleShape)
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


