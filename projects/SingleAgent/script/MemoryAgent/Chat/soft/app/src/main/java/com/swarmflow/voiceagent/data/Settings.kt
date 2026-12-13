package com.swarmflow.voiceagent.data

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import com.swarmflow.voiceagent.voice.VoicePreset

/** 用户自己填的模型接入参数（BYOK：Key 只存在本机）。 */
data class AgentSettings(
    val baseUrl: String = DEFAULT_BASE_URL,
    val model: String = DEFAULT_MODEL,
    val apiKey: String = "",
    val speechRate: Float = 1.0f,
    /** 选中的音色，存的是 [VoicePreset] 的下标而不是模型 sid，换模型也不会错位。 */
    val voiceIndex: Int = VoicePreset.DEFAULT.ordinal,
    /** 重要事宜提醒：打开后每天固定时点主动发一条消息（默认关，不打扰）。 */
    val proactiveEnabled: Boolean = false,
) {
    val isReady: Boolean get() = apiKey.isNotBlank() && baseUrl.isNotBlank()

    companion object {
        const val DEFAULT_BASE_URL = "https://api.deepseek.com"
        const val DEFAULT_MODEL = "deepseek-chat"
    }
}

/**
 * 设置读写。优先用系统 Keystore 加密的 SharedPreferences；个别机型 Keystore 异常时
 * 回退明文并在设置页明确提示（[isEncrypted]）。
 */
class SettingsStore(context: Context) {

    private val prefs: SharedPreferences
    val isEncrypted: Boolean

    init {
        val encrypted = runCatching { openEncrypted(context) }
        if (encrypted.isSuccess) {
            prefs = encrypted.getOrThrow()
            isEncrypted = true
        } else {
            Log.w(TAG, "加密存储不可用，回退明文", encrypted.exceptionOrNull())
            prefs = context.getSharedPreferences(PLAIN, Context.MODE_PRIVATE)
            isEncrypted = false
        }
    }

    var value: AgentSettings
        get() = AgentSettings(
            baseUrl = prefs.getString(KEY_BASE_URL, "").orEmpty().ifBlank { AgentSettings.DEFAULT_BASE_URL },
            model = prefs.getString(KEY_MODEL, "").orEmpty().ifBlank { AgentSettings.DEFAULT_MODEL },
            apiKey = prefs.getString(KEY_API_KEY, "").orEmpty(),
            speechRate = prefs.getFloat(KEY_RATE, 1.0f).coerceIn(0.6f, 1.4f),
            voiceIndex = prefs.getInt(KEY_VOICE, VoicePreset.DEFAULT.ordinal),
            proactiveEnabled = prefs.getBoolean(KEY_PROACTIVE, false),
        )
        set(newValue) {
            prefs.edit()
                .putString(KEY_BASE_URL, newValue.baseUrl)
                .putString(KEY_MODEL, newValue.model)
                .putString(KEY_API_KEY, newValue.apiKey)
                .putFloat(KEY_RATE, newValue.speechRate)
                .putInt(KEY_VOICE, newValue.voiceIndex)
                .putBoolean(KEY_PROACTIVE, newValue.proactiveEnabled)
                .apply()
        }

    private fun openEncrypted(context: Context): SharedPreferences {
        val masterKey = MasterKey.Builder(context)
            .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
            .build()
        return EncryptedSharedPreferences.create(
            context,
            ENCRYPTED,
            masterKey,
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
        )
    }

    private companion object {
        const val TAG = "SettingsStore"
        const val ENCRYPTED = "agent_settings_enc"
        const val PLAIN = "agent_settings"
        const val KEY_BASE_URL = "base_url"
        const val KEY_MODEL = "model"
        const val KEY_API_KEY = "api_key"
        const val KEY_RATE = "speech_rate"
        const val KEY_VOICE = "voice_index"
        const val KEY_PROACTIVE = "proactive_enabled"
    }
}
