package com.swarmflow.voiceagent.voice

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.util.Log
import androidx.core.content.ContextCompat
import org.json.JSONObject
import org.vosk.Model
import org.vosk.Recognizer
import java.io.File
import java.util.zip.ZipInputStream
import kotlin.math.sqrt

/**
 * 端内离线语音识别（Vosk + 中文小模型）。
 *
 * 为什么不用系统的 SpeechRecognizer：系统那套在国产 ROM 上不一定有，在国内网络下联网识别
 * 也连不上 Google 语音服务，等于不可用。自带模型虽然多占 40MB，但在哪台机器上都能跑。
 *
 * 模型以 zip 形式随 APK 分发（assets），首次启动解压到内部存储：
 *   /data/data/<包名>/files/[MODEL_DIR_NAME]
 * 只有开发调试时才走外部目录（`adb push` 到 Android/data/<包名>/files/），
 * 那是 FUSE 路径，部分设备上应用其实读不到，不能当正式分发方式。
 */
class VoskStt(private val context: Context) : SpeechInput {

    override var listener: SpeechInput.Listener? = null

    /** 采到声音的实时电平：界面拿它驱动声波强弱。 */
    override var onLevel: ((Float) -> Unit)? = null

    private var model: Model? = null
    private var worker: Thread? = null

    @Volatile
    private var active = false

    /**
     * 能不能拿到模型：内部已解压、外部投放点有、或者 APK 里自带 zip。
     * 上层据此决定用本引擎还是退回系统识别。
     */
    fun isModelReady(): Boolean =
        hasModel(internalModelDir()) || hasModel(externalModelDir()) || hasBundledModel()

    /**
     * 模型最终要放在内部存储：外部目录是 FUSE，Vosk 要 mmap 几十 MB 的模型，
     * 在模拟器上会直接卡死。外部目录只当“投放点”，首次使用搬进来。
     */
    fun modelDir(): File = internalModelDir()

    private fun internalModelDir(): File = File(context.filesDir, MODEL_DIR_NAME)

    private fun externalModelDir(): File =
        File(context.getExternalFilesDir(null) ?: context.filesDir, MODEL_DIR_NAME)

    private fun hasModel(dir: File): Boolean =
        File(dir, "am/final.mdl").exists() || File(dir, "conf/mfcc.conf").exists()

    private fun hasBundledModel(): Boolean = runCatching {
        context.assets.open(MODEL_ASSET).close()
        true
    }.getOrDefault(false)

    override fun hasPermission(): Boolean = ContextCompat.checkSelfPermission(
        context, Manifest.permission.RECORD_AUDIO
    ) == PackageManager.PERMISSION_GRANTED

    override fun start() {
        if (active) return
        if (!hasPermission()) {
            listener?.onFatal("没有麦克风权限")
            return
        }
        active = true
        worker = Thread({ captureLoop() }, "vosk-stt").apply { start() }
    }

    override fun stop() {
        active = false
        worker?.let { runCatching { it.join(800) } }
        worker = null
    }

    override fun release() {
        stop()
        runCatching { model?.close() }
        model = null
    }

    /**
     * 把一段 WAV 当作用户说的话识别出来。
     *
     * 用于没有可用麦克风的调试环境（模拟器的 host 音频转发常常是死的），
     * 走的是和真麦克风完全相同的识别链路，只跳过 AudioRecord 这一步。
     */
    @Throws(IllegalArgumentException::class)
    fun transcribeWav(file: File): String {
        val pcm = readWavPcm(file)
        Log.i(TAG, "wav=${file.length()}B pcm=${pcm.size}B")
        val loaded = ensureModel()
            ?: throw IllegalStateException("没找到离线识别模型")
        val recognizer = Recognizer(loaded, SAMPLE_RATE.toFloat())
        return try {
            // 一次喂完，让 Vosk 自己判端点
            val endpoint = recognizer.acceptWaveForm(pcm, pcm.size)
            val json = recognizer.finalResult
            Log.i(TAG, "endpoint=$endpoint final=$json")
            textOf(json, "text")
        } finally {
            runCatching { recognizer.close() }
        }
    }

    private fun captureLoop() {
        val loaded = ensureModel() ?: return
        val recognizer = Recognizer(loaded, SAMPLE_RATE.toFloat())
        val minBuffer = AudioRecord.getMinBufferSize(
            SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        ).coerceAtLeast(SAMPLE_RATE / 5 * 2)
        val record = AudioRecord(
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            minBuffer,
        )
        if (record.state != AudioRecord.STATE_INITIALIZED) {
            Log.e(TAG, "AudioRecord 初始化失败 state=${record.state}")
            listener?.onFatal("打不开麦克风，请检查是否被其他应用占用")
            runCatching { record.release() }
            runCatching { recognizer.close() }
            active = false
            return
        }

        val buffer = ByteArray(CHUNK_BYTES)
        record.startRecording()
        try {
            while (active) {
                val read = record.read(buffer, 0, buffer.size)
                if (read <= 0) continue
                // 实时电平：PCM16 小端，每两个字节一个样本
                var energy = 0.0
                val limit = read - (read % 2)
                var i = 0
                while (i < limit) {
                    val lo = buffer[i].toInt() and 0xFF
                    val hi = buffer[i + 1].toInt()
                    val v = ((hi shl 8) or lo).toShort() / 32768f
                    energy += v * v
                    i += 2
                }
                val count = (limit / 2).coerceAtLeast(1)
                onLevel?.invoke((sqrt(energy / count) * 6f).toFloat().coerceIn(0f, 1f))
                if (recognizer.acceptWaveForm(buffer, read)) {
                    val text = textOf(recognizer.result, "text")
                    // 静音段落 Vosk 也会判端点，此时 text 为空，继续听就行，不用重启引擎
                    if (text.isNotBlank()) listener?.onFinal(text)
                } else {
                    val partial = textOf(recognizer.partialResult, "partial")
                    if (partial.isNotBlank()) listener?.onPartial(partial)
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "识别中断", e)
            if (active) listener?.onFatal(e.message ?: "离线识别意外中断")
        } finally {
            runCatching { record.stop() }
            runCatching { record.release() }
            runCatching { recognizer.close() }
        }
    }

    private fun ensureModel(): Model? {
        model?.let { return it }
        synchronized(this) {
            model?.let { return it }
            val started = System.currentTimeMillis()
            if (!hasModel(modelDir())) {
                // 首次启动要解 40MB 的包，不提示的话用户会以为点了没反应
                listener?.onErrorHint("首次启动，正在准备离线识别模型…")
            }
            if (!importModelIfNeeded()) {
                listener?.onFatal("没找到离线识别模型，且安装包内也没有")
                return null
            }
            return try {
                Model(modelDir().absolutePath).also {
                    model = it
                    Log.i(TAG, "模型加载完成 ${System.currentTimeMillis() - started}ms")
                }
            } catch (e: Exception) {
                Log.e(TAG, "模型加载失败", e)
                listener?.onFatal("离线识别模型加载失败：${e.message}")
                null
            }
        }
    }

    /** 把模型准备到内部存储，只需一次：优先用外部投放点，其次解 APK 自带的 zip。 */
    private fun importModelIfNeeded(): Boolean {
        val target = internalModelDir()
        if (hasModel(target)) return true
        val source = externalModelDir()
        if (hasModel(source)) {
            Log.i(TAG, "把外部模型搬到内部存储：${source.absolutePath}")
            return runCatching {
                copyTree(source, target)
                hasModel(target)
            }.getOrElse { e ->
                Log.e(TAG, "模型搬迁失败", e)
                false
            }
        }
        if (!hasBundledModel()) return false
        Log.i(TAG, "首次启动，从 APK 解压模型到内部存储")
        return runCatching {
            unzipAsset(target)
            hasModel(target)
        }.getOrElse { e ->
            Log.e(TAG, "模型解压失败", e)
            target.deleteRecursively()
            false
        }
    }

    private fun unzipAsset(target: File) {
        target.mkdirs()
        context.assets.open(MODEL_ASSET).use { raw ->
            ZipInputStream(raw.buffered()).use { zip ->
                while (true) {
                    val entry = zip.nextEntry ?: break
                    val out = File(target, entry.name)
                    // 防御 zip 里的 ../，解压路径必须落在 target 里面
                    if (!out.canonicalPath.startsWith(target.canonicalPath + File.separator)) {
                        zip.closeEntry()
                        continue
                    }
                    if (entry.isDirectory) {
                        out.mkdirs()
                    } else {
                        out.parentFile?.mkdirs()
                        out.outputStream().use { zip.copyTo(it) }
                    }
                    zip.closeEntry()
                }
            }
        }
    }

    private fun copyTree(source: File, target: File) {
        if (source.isDirectory) {
            target.mkdirs()
            source.listFiles()?.forEach { copyTree(it, File(target, it.name)) }
            return
        }
        target.parentFile?.mkdirs()
        source.inputStream().use { input ->
            target.outputStream().use { output -> input.copyTo(output) }
        }
    }

    /** 只认自己写出来的那一种 WAV：PCM16、单声道、16kHz。 */
    private fun readWavPcm(file: File): ByteArray {
        val bytes = file.readBytes()
        if (bytes.size < 44 || String(bytes, 0, 4, Charsets.US_ASCII) != "RIFF") {
            throw IllegalArgumentException("不是合法的 WAV 文件")
        }
        var pos = 12
        var channels = 0
        var rate = 0
        var bits = 0
        while (pos + 8 <= bytes.size) {
            val id = String(bytes, pos, 4, Charsets.US_ASCII)
            val size = le32(bytes, pos + 4)
            val body = pos + 8
            when (id) {
                "fmt " -> {
                    channels = le16(bytes, body + 2)
                    rate = le32(bytes, body + 4)
                    bits = le16(bytes, body + 14)
                }
                "data" -> {
                    if (channels != 1 || rate != SAMPLE_RATE || bits != 16) {
                        throw IllegalArgumentException(
                            "只支持 16kHz 单声道 PCM16，当前 ${rate}Hz/${channels}ch/${bits}bit"
                        )
                    }
                    val end = (body + size).coerceAtMost(bytes.size)
                    return bytes.copyOfRange(body, end)
                }
            }
            pos = body + size + (size and 1)
        }
        throw IllegalArgumentException("WAV 里找不到 data 段")
    }

    private fun le16(b: ByteArray, at: Int): Int =
        (b[at].toInt() and 0xFF) or ((b[at + 1].toInt() and 0xFF) shl 8)

    private fun le32(b: ByteArray, at: Int): Int =
        le16(b, at) or (le16(b, at + 2) shl 16)

    private fun textOf(json: String, key: String): String =
        runCatching { JSONObject(json).optString(key).trim() }.getOrDefault("")

    private companion object {
        const val TAG = "VoskStt"
        const val SAMPLE_RATE = 16_000
        const val CHUNK_BYTES = 3200 // 100ms
        const val MODEL_DIR_NAME = "vosk-model-small-cn"
        const val MODEL_ASSET = "$MODEL_DIR_NAME.zip"
    }
}
