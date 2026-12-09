package com.swarmflow.voiceagent.voice

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.util.Log
import androidx.core.content.ContextCompat
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineParaformerModelConfig
import com.k2fsa.sherpa.onnx.OnlineRecognizer
import com.k2fsa.sherpa.onnx.OnlineRecognizerConfig
import java.io.File
import java.util.zip.ZipInputStream
import kotlin.math.sqrt

/**
 * 端内流式语音识别（sherpa-onnx + 中文 Paraformer）。
 *
 * 换掉 Vosk 的理由：vosk-model-small-cn 是 Kaldi 时代的 40MB 小模型，口语句子掉字多、
 * 断句靠模型内部硬判；Paraformer 是端到端模型，字错率明显更低，还能边听边出中间结果。
 * 代价是模型大（int8 后约 226MB），所以打 zip 随包分发、首次启动解压。
 *
 * 端点检测用 sherpa-onnx 自带的三条规则（类似 VAD）：静音够久才算一句说完，
 * 不会像 Vosk 那样把一句话从中间切开。
 */
class SherpaStt(private val context: Context) : SpeechInput {

    override var listener: SpeechInput.Listener? = null

    /** 采到声音的实时电平：界面拿它驱动声波强弱。 */
    override var onLevel: ((Float) -> Unit)? = null

    private var recognizer: OnlineRecognizer? = null
    private var worker: Thread? = null

    @Volatile
    private var active = false

    /** 能不能用：内部已解压、外部投放点有、或者 APK 里自带 zip。 */
    fun isModelReady(): Boolean =
        hasModel(modelDir()) || hasModel(externalModelDir()) || hasBundledModel()

    private fun modelDir(): File = File(context.filesDir, MODEL_DIR_NAME)

    private fun externalModelDir(): File =
        File(context.getExternalFilesDir(null) ?: context.filesDir, MODEL_DIR_NAME)

    private fun hasModel(dir: File): Boolean = MODEL_FILES.all { File(dir, it).exists() }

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
        worker = Thread({ captureLoop() }, "sherpa-stt").apply { start() }
    }

    override fun stop() {
        active = false
        worker?.let { runCatching { it.join(800) } }
        worker = null
    }

    override fun release() {
        stop()
        runCatching { recognizer?.release() }
        recognizer = null
    }

    /**
     * 把一段 WAV 当作用户说的话识别出来，给没有可用麦克风的调试环境用。
     * 走的是和真麦克风相同的模型与解码器，只跳过 AudioRecord 这一步。
     */
    @Throws(IllegalArgumentException::class)
    fun transcribeWav(file: File): String {
        val pcm = readWavPcm(file)
        val asr = ensureRecognizer() ?: throw IllegalStateException("没找到离线识别模型")
        val stream = asr.createStream()
        return try {
            val samples = FloatArray(pcm.size / 2) { i ->
                val lo = pcm[i * 2].toInt() and 0xFF
                val hi = pcm[i * 2 + 1].toInt()
                ((hi shl 8) or lo).toShort() / 32768f
            }
            stream.acceptWaveform(samples, SAMPLE_RATE)
            stream.inputFinished()
            while (asr.isReady(stream)) asr.decode(stream)
            asr.getResult(stream).text.trim().also {
                Log.i(TAG, "wav 识别 ${file.length()}B -> «$it»")
            }
        } finally {
            runCatching { stream.release() }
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

    private fun captureLoop() {
        val asr = ensureRecognizer() ?: return
        val stream = asr.createStream()
        val minBuffer = AudioRecord.getMinBufferSize(
            SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        ).coerceAtLeast(CHUNK_SAMPLES * 2 * 2)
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
            runCatching { stream.release() }
            active = false
            return
        }

        val pcm = ShortArray(CHUNK_SAMPLES)
        var lastPartial = ""
        record.startRecording()
        try {
            while (active) {
                val read = record.read(pcm, 0, pcm.size)
                if (read <= 0) continue
                val samples = FloatArray(read) { pcm[it] / 32768f }
                // 实时电平：安静时接近 0，说话时明显抬起
                var energy = 0.0
                for (s in samples) energy += s * s
                onLevel?.invoke((sqrt(energy / read) * 6f).toFloat().coerceIn(0f, 1f))
                stream.acceptWaveform(samples, SAMPLE_RATE)
                while (asr.isReady(stream)) asr.decode(stream)

                val text = asr.getResult(stream).text.trim()
                if (asr.isEndpoint(stream)) {
                    // 一句话说完了：有内容就交上去，然后清空流接着听。静音段 text 为空，忽略即可
                    if (text.isNotBlank()) listener?.onFinal(text)
                    lastPartial = ""
                    asr.reset(stream)
                } else if (text.isNotBlank() && text != lastPartial) {
                    lastPartial = text
                    listener?.onPartial(text)
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "识别中断", e)
            if (active) listener?.onFatal(e.message ?: "离线识别意外中断")
        } finally {
            runCatching { record.stop() }
            runCatching { record.release() }
            runCatching { stream.release() }
        }
    }

    private fun ensureRecognizer(): OnlineRecognizer? {
        recognizer?.let { return it }
        synchronized(this) {
            recognizer?.let { return it }
            val started = System.currentTimeMillis()
            if (!hasModel(modelDir())) {
                // 首次启动要解 226MB，不提示的话用户会以为点了没反应
                listener?.onErrorHint("首次启动，正在准备离线识别模型…")
            }
            if (!importModelIfNeeded()) {
                listener?.onFatal("没找到离线识别模型，且安装包内也没有")
                return null
            }
            return runCatching {
                val dir = modelDir().absolutePath
                val config = OnlineRecognizerConfig(
                    modelConfig = OnlineModelConfig(
                        paraformer = OnlineParaformerModelConfig(
                            encoder = "$dir/encoder.int8.onnx",
                            decoder = "$dir/decoder.int8.onnx",
                        ),
                        tokens = "$dir/tokens.txt",
                        numThreads = 2,
                        debug = false,
                        provider = "cpu",
                        modelType = "paraformer",
                    ),
                    enableEndpoint = true,
                    decodingMethod = "greedy_search",
                )
                OnlineRecognizer(assetManager = null, config = config).also {
                    recognizer = it
                    Log.i(TAG, "模型加载完成 ${System.currentTimeMillis() - started}ms")
                }
            }.getOrElse { e ->
                Log.e(TAG, "模型加载失败", e)
                listener?.onFatal("离线识别模型加载失败：${e.message}")
                null
            }
        }
    }

    /** 模型就位（只需一次）：优先外部投放点，其次解 APK 自带的 zip。 */
    private fun importModelIfNeeded(): Boolean {
        val target = modelDir()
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
        Log.i(TAG, "首次启动，从 APK 解压识别模型")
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

    private companion object {
        const val TAG = "SherpaStt"
        const val SAMPLE_RATE = 16_000
        const val CHUNK_SAMPLES = 1600 // 100ms
        const val MODEL_DIR_NAME = "paraformer-streaming-zh"
        const val MODEL_ASSET = "$MODEL_DIR_NAME.zip"

        /** 缺任何一个都当没装好，宁可重新解压一次。 */
        val MODEL_FILES = listOf("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt")
    }
}
