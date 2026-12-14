package com.swarmflow.voiceagent.ui

import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.swarmflow.voiceagent.core.AgentLoop
import com.swarmflow.voiceagent.core.ChatMessage
import com.swarmflow.voiceagent.core.ChatUi

/**
 * 打字交互：极简聊天界面，只走「输入 → LLM → 输出」，不经过识别和播报。
 *
 * 记忆与语音共用同一份，所以这里能看到之前语音聊过的内容；
 * 布局按微信习惯：对方在左（浅色气泡）、自己在右（主题色气泡）。
 */
@Composable
fun ChatScreen(loop: AgentLoop, onBack: () -> Unit) {
    val chat by loop.chat.collectAsStateWithLifecycle()
    var input by remember { mutableStateOf("") }
    // 先等历史加载完再渲染列表：否则会先画出顶部再滑到底，切换那一下很闪
    var ready by remember { mutableStateOf(false) }
    // 键盘高度：弹出时列表会被压短，要重新贴到底，否则最后几条被输入框盖住
    val imeHeight = WindowInsets.ime.getBottom(LocalDensity.current)

    LaunchedEffect(Unit) {
        loop.loadChatHistory()
        ready = true
    }

    // 只有「打字页在组合中 + 应用真正在前台」才算 chatVisible。
    // 坑在 DisposableEffect 只跟踪是否在组合里：按 Home 切后台时组合并不销毁，
    // 老写法会让 chatVisible 停在 true，于是应用在后台时到点的提醒被误 cancel——
    // 只剩响铃、通知栏却没卡片（正是那次实测暴露的问题）。
    // 叠一层生命周期：ON_PAUSE/ON_STOP 立即置 false，把通知交还给系统闹钟那条链路正常发。
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var foreground by remember {
        mutableStateOf(lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED))
    }
    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _, event ->
            foreground = event == Lifecycle.Event.ON_RESUME
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
    DisposableEffect(foreground) {
        loop.setChatVisible(foreground)
        onDispose { loop.setChatVisible(false) }
    }

    fun send() {
        val text = input.trim()
        if (text.isEmpty() || chat.busy) return
        loop.sendText(text)
        input = ""
    }

    // 右往左拖 = 回语音；和语音页的“左往右进打字”对称，两边都只靠滑动
    var dragX by remember { mutableStateOf(0f) }
    Column(
        modifier = Modifier
            .fillMaxSize()
            .imePadding()
            .pointerInput(onBack) {
                detectHorizontalDragGestures(
                    onDragStart = { dragX = 0f },
                    onHorizontalDrag = { _, amount -> dragX += amount },
                    onDragEnd = {
                        if (dragX < -size.width * 0.22f) onBack()
                        dragX = 0f
                    },
                    onDragCancel = { dragX = 0f },
                )
            }
    ) {
        if (!ready) {
            // 加载一般只有几十毫秒，留白比“先顶层再滚到底”好看
            Spacer(Modifier.weight(1f))
        } else {
            ChatList(chat = chat, imeHeight = imeHeight, modifier = Modifier.weight(1f))
        }

        Surface(color = MaterialTheme.colorScheme.surface) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 10.dp, vertical = 8.dp),
                verticalAlignment = Alignment.Bottom,
            ) {
                OutlinedTextField(
                    value = input,
                    onValueChange = { input = it },
                    modifier = Modifier.weight(1f),
                    placeholder = { Text("说点什么…") },
                    maxLines = 4,
                    shape = RoundedCornerShape(20.dp),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(onSend = { send() }),
                )
                Spacer(Modifier.width(8.dp))
                FilledIconButton(
                    onClick = { send() },
                    enabled = input.isNotBlank() && !chat.busy,
                ) {
                    Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "发送")
                }
            }
        }
    }
}

/**
 * 消息列表。
 *
 * 首帧就把“最后一条”当作初始位置直接渲染（不带动画），从语音界面切进来时
 * 不会再看到“从顶部快速滚到底”的闪动；之后有新消息才做平滑滚动。
 */
@Composable
private fun ChatList(chat: ChatUi, imeHeight: Int, modifier: Modifier = Modifier) {
    // 出厂设定占列表第一项：它和对话一样都是 memory.md 的内容
    val preamble = chat.preamble.isNotBlank()
    val header = if (preamble) 1 else 0
    val total = header + chat.messages.size + if (chat.streaming.isNotEmpty()) 1 else 0
    val listState = rememberLazyListState(
        initialFirstVisibleItemIndex = (total - 1).coerceAtLeast(0)
    )
    // 新消息 / 流式增长 / 键盘变化都直接贴底（包括“最后一条比屏幕高”的情况）
    LaunchedEffect(total, chat.streaming.length, imeHeight) {
        if (total > 0) listState.snapToBottom()
    }
    LazyColumn(
        state = listState,
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (preamble) {
            item { PreambleCard(chat.preamble) }
        }
        for (index in chat.messages.indices) {
            item { Bubble(chat.messages[index]) }
        }
        if (chat.streaming.isNotEmpty()) {
            item { Bubble(ChatMessage("assistant", chat.streaming)) }
        }
    }
}

/**
 * 滚到最后一条并确保它的**底部**可见。
 *
 * `scrollToItem` 只把 item 顶部对齐：气泡比屏幕高时，最后几行仍会被输入框挡住，
 * 所以先滚过去，等一帧布局更新后，再把超出视口的部分推上来。
 */
private suspend fun LazyListState.snapToBottom() {
    val count = layoutInfo.totalItemsCount
    if (count <= 0) return
    scrollToItem(count - 1)
    withFrameNanos { }
    val info = layoutInfo
    val last = info.visibleItemsInfo.lastOrNull() ?: return
    val overflow = last.offset + last.size - info.viewportEndOffset
    if (overflow > 0) scrollBy(overflow.toFloat())
}

/**
 * 出厂设定卡片：memory.md 的第一段。
 * 它不参与对话往返，但属于记忆内容，所以放在列表最顶部；用浅色小字与气泡区分。
 */
@Composable
private fun PreambleCard(text: String) {
    Surface(
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
        shape = RoundedCornerShape(12.dp),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(12.dp)) {
            Text(
                text = "出厂设定 · memory.md",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Spacer(Modifier.height(6.dp))
            Text(
                text = text,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** 一条消息：对方左、自己右；气泡最大宽度限制在屏宽约 78%，长段落自动换行。 */
@Composable
private fun Bubble(message: ChatMessage) {
    val mine = message.role == "user"
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start,
    ) {
        Surface(
            color = if (mine) {
                MaterialTheme.colorScheme.primary
            } else {
                MaterialTheme.colorScheme.surfaceVariant
            },
            shape = RoundedCornerShape(
                topStart = 16.dp,
                topEnd = 16.dp,
                bottomStart = if (mine) 16.dp else 4.dp,
                bottomEnd = if (mine) 4.dp else 16.dp,
            ),
            // 极轻的投影：米色背景上让气泡有纸张层次
            shadowElevation = 1.dp,
            modifier = Modifier.widthIn(max = 300.dp),
        ) {
            Text(
                text = message.text,
                modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp),
                style = MaterialTheme.typography.bodyMedium,
                color = if (mine) {
                    MaterialTheme.colorScheme.onPrimary
                } else {
                    MaterialTheme.colorScheme.onSurface
                },
            )
        }
    }
}
