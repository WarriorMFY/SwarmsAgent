package com.swarmflow.voiceagent.llm

import com.swarmflow.voiceagent.data.AgentPrompt
import com.swarmflow.voiceagent.data.AgentSettings
import com.swarmflow.voiceagent.memory.ChatTurn
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

class LlmException(message: String) : IOException(message)

/**
 * OpenAI 兼容端点的流式客户端（BYOK：Key 来自本机设置）。
 *
 * [stream] 把 `choices[0].delta.content` 作为增量吐出，上层边收边切句边播；
 * [complete] 是不流式的一次性调用，只用来压缩记忆摘要。
 */
class LlmClient(private val settingsProvider: () -> AgentSettings) {

    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .writeTimeout(20, TimeUnit.SECONDS)
        .build()

    fun stream(
        turns: List<ChatTurn>,
        summary: String,
        userText: String,
        suffix: String = "",
    ): Flow<String> = flow {
        val settings = settingsProvider()
        if (settings.apiKey.isBlank()) throw LlmException("请先在设置里填入 API Key")

        val call = http.newCall(buildRequest(settings, turns, summary, userText, stream = true, suffix = suffix))
        val job = currentCoroutineContext()[Job]
        val handle = job?.invokeOnCompletion { call.cancel() }
        try {
            val response = withContext(Dispatchers.IO) { call.execute() }
            response.use { resp ->
                if (!resp.isSuccessful) throw LlmException(httpMessage(resp.code))
                val source = resp.body?.source() ?: throw LlmException("模型没有返回内容")
                while (true) {
                    val line = source.readUtf8Line() ?: break
                    currentCoroutineContext().ensureActive()
                    if (!line.startsWith("data:")) continue
                    val payload = line.removePrefix("data:").trim()
                    if (payload.isEmpty()) continue
                    if (payload == "[DONE]") break
                    val delta = contentOf(payload)
                    if (delta.isNotEmpty()) emit(delta)
                }
            }
        } finally {
            handle?.dispose()
        }
    }.flowOn(Dispatchers.IO)

    /**
     * 严格版记忆专用：system 由调用方给定（整份 memory.md），这里不再拼接任何固定提示词。
     *
     * messages 只有 system + user 两条：历史全部在 system 里，随记忆文件一起增长。
     * 解析逻辑与 [stream] 保持一致，但没有复用 [buildRequest]/[stream] 的方法体——
     * 原实现（人设 + 摘要 + 窗口）保持原样，两条路径互不影响。
     *
     * @param temperature 采样温度。打字/语音通道用默认 0.6 保持口语感；
     *   主动提醒（poke）传低温，让「没有可提醒就回静默」这类指令更稳定地被遵守，
     *   减少模型把「静默」夹进一长句解释里导致误发通知的情况。
     */
    fun streamWithSystem(system: String, userText: String, temperature: Double = 0.6): Flow<String> = flow {
        val settings = settingsProvider()
        if (settings.apiKey.isBlank()) throw LlmException("请先在设置里填入 API Key")

        val body = JSONObject().apply {
            put("model", settings.model)
            put("stream", true)
            put("temperature", temperature)
            put("max_tokens", MAX_ANSWER_TOKENS)
            put(
                "messages", JSONArray().apply {
                    put(JSONObject().put("role", "system").put("content", system))
                    put(JSONObject().put("role", "user").put("content", userText))
                }
            )
        }.toString().toRequestBody(JSON)

        val request = Request.Builder()
            .url(endpoint(settings.baseUrl))
            .header("Authorization", "Bearer ${settings.apiKey}")
            .header("Accept", "text/event-stream")
            .post(body)
            .build()

        val call = http.newCall(request)
        val handle = currentCoroutineContext()[Job]?.invokeOnCompletion { call.cancel() }
        try {
            val response = withContext(Dispatchers.IO) { call.execute() }
            response.use { resp ->
                if (!resp.isSuccessful) throw LlmException(httpMessage(resp.code))
                val source = resp.body?.source() ?: throw LlmException("模型没有返回内容")
                while (true) {
                    val line = source.readUtf8Line() ?: break
                    currentCoroutineContext().ensureActive()
                    if (!line.startsWith("data:")) continue
                    val payload = line.removePrefix("data:").trim()
                    if (payload.isEmpty()) continue
                    if (payload == "[DONE]") break
                    val delta = contentOf(payload)
                    if (delta.isNotEmpty()) emit(delta)
                }
            }
        } finally {
            handle?.dispose()
        }
    }.flowOn(Dispatchers.IO)

    /** 非流式调用，给记忆摘要用。 */
    suspend fun complete(system: String, user: String, maxTokens: Int = 220): String =
        withContext(Dispatchers.IO) {
            val settings = settingsProvider()
            if (settings.apiKey.isBlank()) throw LlmException("缺少 API Key")
            val body = JSONObject().apply {
                put("model", settings.model)
                put("stream", false)
                put("temperature", 0.2)
                put("max_tokens", maxTokens)
                put(
                    "messages", JSONArray().apply {
                        put(JSONObject().put("role", "system").put("content", system))
                        put(JSONObject().put("role", "user").put("content", user))
                    }
                )
            }.toString().toRequestBody(JSON)

            val request = Request.Builder()
                .url(endpoint(settings.baseUrl))
                .header("Authorization", "Bearer ${settings.apiKey}")
                .post(body)
                .build()

            val call = http.newCall(request)
            val handle = currentCoroutineContext()[Job]?.invokeOnCompletion { call.cancel() }
            try {
                call.execute().use { resp ->
                    val text = resp.body?.string().orEmpty()
                    if (!resp.isSuccessful) throw LlmException(httpMessage(resp.code))
                    JSONObject(text)
                        .optJSONArray("choices")
                        ?.optJSONObject(0)
                        ?.optJSONObject("message")
                        ?.let { if (it.isNull("content")) "" else it.optString("content") }
                        .orEmpty()
                }
            } finally {
                handle?.dispose()
            }
        }

    private fun buildRequest(
        settings: AgentSettings,
        turns: List<ChatTurn>,
        summary: String,
        userText: String,
        stream: Boolean,
        suffix: String = "",
    ): Request {
        val messages = JSONArray().apply {
            put(JSONObject().put("role", "system").put("content", systemPrompt(summary, suffix)))
            turns.forEach { turn ->
                put(JSONObject().put("role", turn.role).put("content", turn.text))
            }
            put(JSONObject().put("role", "user").put("content", userText))
        }
        val body = JSONObject().apply {
            put("model", settings.model)
            put("stream", stream)
            put("temperature", 0.6)
            put("max_tokens", MAX_ANSWER_TOKENS)
            put("messages", messages)
        }.toString().toRequestBody(JSON)

        return Request.Builder()
            .url(endpoint(settings.baseUrl))
            .header("Authorization", "Bearer ${settings.apiKey}")
            .header("Accept", if (stream) "text/event-stream" else "application/json")
            .post(body)
            .build()
    }

    /** 通用人设 + 摘要 + 通道后缀；后缀由语音/打字两条路径各自传入。 */
    private fun systemPrompt(summary: String, suffix: String = ""): String {
        val parts = buildList {
            add(SYSTEM_PROMPT)
            if (summary.isNotBlank()) add("已知的用户信息与更早的对话摘要：\n$summary")
            if (suffix.isNotBlank()) add(suffix)
        }
        return parts.joinToString("\n\n")
    }

    private fun endpoint(baseUrl: String): String {
        val base = baseUrl.trim().trimEnd('/')
        return when {
            base.endsWith("/chat/completions") -> base
            else -> "$base/chat/completions"
        }
    }

    private fun contentOf(payload: String): String = runCatching {
        val choices = JSONObject(payload).optJSONArray("choices") ?: return ""
        val delta = choices.optJSONObject(0)?.optJSONObject("delta") ?: return ""
        if (delta.isNull("content")) "" else delta.optString("content")
    }.getOrDefault("")

    private fun httpMessage(code: Int): String = when {
        code == 401 -> "API Key 无效或已过期"
        code == 402 -> "账户余额不足"
        code == 403 -> "无权访问该模型"
        code == 404 -> "接口地址不对，检查 Base URL"
        code == 429 -> "请求太频繁，稍后再说"
        code in 500..599 -> "模型服务异常（HTTP $code）"
        else -> "请求失败（HTTP $code）"
    }

    private companion object {
        val JSON = "application/json; charset=utf-8".toMediaType()
        const val MAX_ANSWER_TOKENS = 600

        /** 通用人设：和严格模式下写进 memory.md 的“出厂设定”是同一个常量。 */
        val SYSTEM_PROMPT = AgentPrompt.BASE
    }
}
