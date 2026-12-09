package com.swarmflow.voiceagent.ui

import android.Manifest
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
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
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.swarmflow.voiceagent.core.AgentLoop
import com.swarmflow.voiceagent.core.AgentState
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * 语音交互的内容区：一个按钮 + 一行状态 + 最多四行回显。
 *
 * 记忆用量和设置已经上提到 AppTopBar，**这里的顶部不随页面变化**；
 * 本页只负责手势（向右拖 = 切到打字）和中间的内容。
 */
@Composable
fun VoiceScreen(loop: AgentLoop, onOpenChat: () -> Unit = {}) {
    val ui by loop.ui.collectAsStateWithLifecycle()
    val level by loop.level.collectAsStateWithLifecycle()

    // 权限授回来后要按当初的意图启动：短按走短句，长按走持续侦听
    var pendingLong by remember { mutableStateOf(false) }
    val micPermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            if (pendingLong) loop.beginLongListening() else loop.start()
        } else {
            loop.reportPermissionDenied()
        }
        pendingLong = false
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

            if (ui.state == AgentState.IDLE) {
                Spacer(Modifier.height(6.dp))
                Text(
                    text = "长按 0.8 秒进入持续侦听",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }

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
                level = level,
                onTap = {
                    when (ui.state) {
                        AgentState.IDLE, AgentState.ERROR -> {
                            if (loop.hasMicPermission()) {
                                loop.start()
                            } else {
                                pendingLong = false
                                micPermission.launch(Manifest.permission.RECORD_AUDIO)
                            }
                        }
                        AgentState.LONG_LISTENING -> loop.endLongListening()
                        else -> loop.pause()
                    }
                },
                onLongStart = {
                    if (loop.hasMicPermission()) {
                        loop.beginLongListening()
                    } else {
                        pendingLong = true
                        micPermission.launch(Manifest.permission.RECORD_AUDIO)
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
private fun StartPauseButton(
    state: AgentState,
    level: Float,
    onTap: () -> Unit,
    onLongStart: () -> Unit,
) {
    val running = state != AgentState.IDLE && state != AgentState.ERROR

    val target = when (state) {
        AgentState.IDLE -> MaterialTheme.colorScheme.primary
        AgentState.ERROR -> MaterialTheme.colorScheme.error
        // 状态色也统一到森林系：听=活绿、长听=深绿、想=暖橙、说=深绿
        AgentState.LISTENING -> Color(0xFF4C7A3E)
        AgentState.LONG_LISTENING -> Color(0xFF35502A)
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

    // 声波相位：侦听/播放期间一直跑，四圈错开相位看起来就是连续波纹
    val listening = state == AgentState.LISTENING || state == AgentState.LONG_LISTENING
    val speaking = state == AgentState.SPEAKING
    val wavePhase by breath.animateFloat(
        initialValue = 0f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(tween(2000, easing = LinearEasing)),
        label = "wavePhase",
    )
    // UI 层再插一层值动画：电平目标每 100ms 才更新，直接画会跳
    val smoothLevel by animateFloatAsState(
        targetValue = level,
        animationSpec = tween(160),
        label = "levelSmoothing",
    )

    // 长按进度：IDLE 时按住会从 0 画到 1，满了才进入持续侦听
    var holdProgress by remember { mutableStateOf(0f) }
    // 计时协程的宿主：PointerInputScope 不是 CoroutineScope，得单独拿一个
    val holdScope = rememberCoroutineScope()

    Box(
        contentAlignment = Alignment.Center,
        modifier = Modifier.size(440.dp),
    ) {
        // 声波：侦听时从外往里收（像被吸进话筒），播放时从中心往外扩（像声音散出去）
        if (listening || speaking) {
            Canvas(modifier = Modifier.size(440.dp)) {
                val baseRadius = 80.dp.toPx()
                // 侦听与播放共用同一套流动参数，唯一区别是方向：侦听从外向内、播放从内向外
                val energy = 0.45f + 0.75f * smoothLevel
                val maxRadius = baseRadius + 100.dp.toPx() * energy
                val alphaBase = 0.25f + 0.65f * smoothLevel
                val waveColor = if (listening) Color(0xFF4C7A3E) else Color(0xFF35502A)
                repeat(RING_COUNT) { index ->
                    val p = (wavePhase + index / RING_COUNT.toFloat()) % 1f
                    val radius = if (listening) {
                        // 向外 → 向内：从最大半径收向按钮边缘
                        maxRadius - (maxRadius - baseRadius) * p
                    } else {
                        // 中心 → 向外：从按钮边缘扩到最大半径
                        baseRadius + (maxRadius - baseRadius) * p
                    }
                    drawCircle(
                        color = waveColor.copy(alpha = alphaBase * (1f - p)),
                        radius = radius,
                        center = center,
                        style = Stroke(width = 3.dp.toPx()),
                    )
                }
            }
        }

        // 进度环：长按期间在外围画一圈，满了才进长句模式
        if (holdProgress > 0f) {
            Canvas(modifier = Modifier.size(178.dp)) {
                drawArc(
                    color = Color(0xFF5F7F4A),
                    startAngle = -90f,
                    sweepAngle = 360f * holdProgress,
                    useCenter = false,
                    style = Stroke(width = 6.dp.toPx(), cap = StrokeCap.Round),
                )
            }
        }

        Box(
            modifier = Modifier
                .size(160.dp)
                // 柔和投影，让圆按钮从纸面上“浮”起来一点
                .shadow(12.dp, CircleShape)
                .scale(scale)
                .clip(CircleShape)
                .background(color)
                .pointerInput(state) {
                    detectTapGestures(
                        onPress = {
                            val startable = state == AgentState.IDLE || state == AgentState.ERROR
                            if (!startable) {
                                // 已运行：点一下就是暂停 / 发送
                                tryAwaitRelease()
                                onTap()
                                return@detectTapGestures
                            }
                            var triggered = false
                            val holdJob = holdScope.launch {
                                val begin = System.currentTimeMillis()
                                while (true) {
                                    val p =
                                        (System.currentTimeMillis() - begin) / HOLD_TO_LONG_MS.toFloat()
                                    holdProgress = p.coerceIn(0f, 1f)
                                    if (p >= 1f) break
                                    delay(16)
                                }
                                triggered = true
                                holdProgress = 0f
                                onLongStart()
                            }
                            tryAwaitRelease()
                            holdJob.cancel()
                            holdProgress = 0f
                            // 没按满就当成普通短按
                            if (!triggered) onTap()
                        },
                    )
                },
            contentAlignment = Alignment.Center,
        ) {
            Text(
                text = when {
                    state == AgentState.LONG_LISTENING -> "发送"
                    running -> "暂停"
                    else -> "开始"
                },
                style = MaterialTheme.typography.headlineSmall,
                color = Color.White,
            )
        }
    }
}

/** 声波环数：四圈错相，波纹更密、更直观。 */
private const val RING_COUNT = 4

/** 长按多久进入持续侦听（同时是进度环走完一圈的时长）。 */
private const val HOLD_TO_LONG_MS = 800L


