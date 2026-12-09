package com.swarmflow.voiceagent.voice

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.os.Handler
import android.os.Looper
import android.util.Log
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.OfflineTtsConfig
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsVitsModelConfig
import java.io.File
import java.io.FileOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.zip.ZipInputStream

/**
 * 端内离线语音播报（sherpa-onnx + 中文 VITS 模型）。
 *
 * 存在的理由：国产 ROM 上非常常见「有 TextToSpeech 但没有中文语音包」，
 * `setLanguage` 返回 LANG_MISSING_DATA，用户能听到的只有一句「缺少中文语音包」。
 * 把 40MB 的中文模型打进 APK，装完就能说话，不依赖系统、不依赖网络。
 *
 * 模型以 zip 形式随 APK 分发，首次启动解压到内部存储（外部目录在部分 ROM 上应用读不到）：
 *   /data/data/<包名>/files/[MODEL_DIR_NAME]
 *
 * 生成不是流式的：每句独立 synthesize 再播放，所以是"一句接一句"的播报，
 * 但队列与 [Tts] 保持一致，上层状态机不用区分。
 */
class VitsTts(private val context: Context) : Speaker {

    override var onQueueDrained: (() -> Unit)? = null
    override var onUnavailable: (() -> Unit)? = null

    private val main = Handler(Looper.getMainLooper())
    private val queue = LinkedBlockingQueue<String>()

    private var engine: OfflineTts? = null
    private var worker: Thread? = null
    private var track: AudioTrack? = null

    @Volatile
    private var rate = 1.0f

    /** 当前音色对应的模型说话人编号。aishell3 是多说话人模型，换 sid 就是换人声。 */
    @Volatile
    private var speakerId = VoicePreset.DEFAULT.sid

    @Volatile
    private var streamEnded = false

    /** 本轮被打断：正在播放的音频要立刻停，队列里剩下的丢掉。 */
    @Volatile
    private var cancelled = false

    @Volatile
    private var running = false

    /** 模型装载中（避免重复进去 load 几十 MB）。 */
    private val loadLock = Any()

    /** 模型是否具备（内部已解压 / 外部投放点 / APK 自带），只查一次。 */
    private val modelReady: Boolean by lazy {
        hasModel(modelDir()) || hasModel(externalModelDir()) || hasBundledModel()
    }

    fun isModelReady(): Boolean = modelReady

    override val isAvailable: Boolean get() = modelReady

    private fun modelDir(): File = File(context.filesDir, MODEL_DIR_NAME)

    private fun externalModelDir(): File =
        File(context.getExternalFilesDir(null) ?: context.filesDir, MODEL_DIR_NAME)

    private fun hasModel(dir: File): Boolean =
        MODEL_FILES.any { File(dir, it).exists() }

    private fun hasBundledModel(): Boolean = runCatching {
        context.assets.open(MODEL_ASSET).close()
        true
    }.getOrDefault(false)

    override fun init() {
        if (running) return
        running = true
        worker = Thread({ loop() }, "vits-tts").apply {
            priority = Thread.NORM_PRIORITY - 1
            start()
        }
    }

    override fun setRate(value: Float) {
        rate = value.coerceIn(0.6f, 1.4f)
    }

    /** 可选音色数。不是 174——只暴露经实测筛选过的 [VoicePreset] 那 5 个。 */
    override val voiceCount: Int get() = VoicePreset.entries.size

    /**
     * 切换音色。[id] 是 [VoicePreset] 的下标，不是模型 sid：
     * 下标稳定，sid 只在这里出现，换模型不影响设置里存的值。
     */
    override fun setVoice(id: Int) {
        speakerId = VoicePreset.of(id).sid
    }

    /**
     * 调试用：让多个音色念同一句话并存成 wav，事后再按声学指标挑人声。
     * 只能从后台线程调（合成是同步的）。这里遍历的是模型真实的说话人编号，
     * 不是 [voiceCount]（那只是对外开放的预设数量）。
     */
    fun dumpVoices(text: String, outDir: File, ids: IntProgression): Int {
        val tts = ensureEngine() ?: return 0
        val total = runCatching { tts.numSpeakers() }.getOrDefault(0)
        if (!outDir.exists()) outDir.mkdirs()
        var done = 0
        for (id in ids) {
            if (id < 0 || id >= total) continue
            val audio = runCatching { tts.generate(text, id, 1.0f) }
                .onFailure { Log.e(TAG, "音色 $id 合成失败", it) }
                .getOrNull() ?: continue
            val file = File(outDir, "spk_%03d_%d.wav".format(id, audio.sampleRate))
            runCatching {
                writeWav(file, audio.samples, audio.sampleRate)
                done++
            }.onFailure { Log.e(TAG, "写 wav 失败：$file", it) }
        }
        Log.i(TAG, "导出 $done 个音色样本 -> ${outDir.absolutePath}")
        return done
    }

    private fun writeWav(file: File, samples: FloatArray, sampleRate: Int) {
        val pcm = ByteArray(samples.size * 2)
        for (i in samples.indices) {
            val v = (samples[i].coerceIn(-1f, 1f) * 32767f).toInt()
            pcm[i * 2] = (v and 0xFF).toByte()
            pcm[i * 2 + 1] = ((v shr 8) and 0xFF).toByte()
        }
        val header = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
        header.put("RIFF".toByteArray()).putInt(36 + pcm.size).put("WAVE".toByteArray())
        header.put("fmt ".toByteArray()).putInt(16).putShort(1).putShort(1)
        header.putInt(sampleRate).putInt(sampleRate * 2).putShort(2).putShort(16)
        header.put("data".toByteArray()).putInt(pcm.size)
        FileOutputStream(file).use { out ->
            out.write(header.array())
            out.write(pcm)
        }
    }

    override fun beginTurn() {
        cancelled = false
        streamEnded = false
        queue.clear()
    }

    override fun enqueue(sentence: String) {
        val text = sentence.trim()
        if (text.isEmpty() || cancelled) return
        queue.offer(text)
    }

    override fun markStreamEnd() {
        streamEnded = true
    }

    override fun stopAndClear() {
        cancelled = true
        streamEnded = false
        queue.clear()
        runCatching { track?.pause() }
        runCatching { track?.flush() }
    }

    override fun shutdown() {
        running = false
        cancelled = true
        queue.clear()
        worker?.interrupt()
        worker = null
        runCatching { track?.release() }
        track = null
        runCatching { engine?.release() }
        engine = null
    }

    private fun loop() {
        while (running) {
            val text = try {
                queue.poll(80, TimeUnit.MILLISECONDS)
            } catch (e: InterruptedException) {
                return
            }
            if (text == null) {
                if (streamEnded && !cancelled) {
                    streamEnded = false
                    main.post { onQueueDrained?.invoke() }
                }
                continue
            }
            if (cancelled) continue

            val tts = ensureEngine()
            if (tts == null) {
                // 引擎起不来：别再耗着，交给上层按文字模式继续
                main.post { onUnavailable?.invoke() }
                return
            }
            val started = System.currentTimeMillis()
            // 换过模型时旧 sid 可能越界，念之前对模型自报的人数再收一下
            val total = runCatching { tts.numSpeakers() }.getOrDefault(1)
            val sid = speakerId.coerceIn(0, (total - 1).coerceAtLeast(0))
            val cost = runCatching { tts.generate(text, sid, rate) }
                .onFailure { Log.e(TAG, "合成失败：$text", it) }
                .getOrNull() ?: continue
            Log.i(
                TAG,
                "合成 ${System.currentTimeMillis() - started}ms  ${cost.samples.size} 点" +
                    "  ${cost.sampleRate}Hz  音色 $sid  «$text»",
            )
            if (cancelled) continue
            play(cost.samples, cost.sampleRate)
        }
    }

    private fun ensureEngine(): OfflineTts? {
        engine?.let { return it }
        synchronized(loadLock) {
            engine?.let { return it }
            val started = System.currentTimeMillis()
            if (!prepareModel()) {
                Log.e(TAG, "模型缺失，无法使用端内播报")
                return null
            }
            return runCatching {
                val dir = modelDir().absolutePath
                val config = OfflineTtsConfig(
                    model = OfflineTtsModelConfig(
                        vits = OfflineTtsVitsModelConfig(
                            model = "$dir/$MODEL_ONNX",
                            lexicon = "$dir/lexicon.txt",
                            tokens = "$dir/tokens.txt",
                        ),
                        numThreads = 2,
                        debug = false,
                        provider = "cpu",
                    ),
                    ruleFsts = "$dir/number.fst,$dir/date.fst,$dir/phone.fst",
                    maxNumSentences = 1,
                )
                OfflineTts(assetManager = null, config = config).also {
                    engine = it
                    Log.i(TAG, "引擎就绪 ${System.currentTimeMillis() - started}ms")
                }
            }.getOrElse { e ->
                Log.e(TAG, "引擎初始化失败", e)
                null
            }
        }
    }

    /** 模型就位（只需一次）：优先外部投放点，其次解 APK 自带的 zip。 */
    private fun prepareModel(): Boolean {
        val target = modelDir()
        if (hasModel(target)) return true
        val source = externalModelDir()
        if (hasModel(source)) {
            Log.i(TAG, "把外部模型搬到内部存储：${source.absolutePath}")
            return runCatching {
                copyTree(source, target)
                hasModel(target)
            }.getOrElse { e -> Log.e(TAG, "模型搬迁失败", e); false }
        }
        if (!hasBundledModel()) return false
        Log.i(TAG, "首次启动，从 APK 解压播报模型")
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

    /** 把 float 采样写成 PCM16 播出去；期间可以被 [stopAndClear] 打断。 */
    private fun play(samples: FloatArray, sampleRate: Int) {
        if (samples.isEmpty()) return
        val pcm = ShortArray(samples.size) { i ->
            (samples[i].coerceIn(-1f, 1f) * 32767f).toInt().toShort()
        }
        val minBuffer = AudioTrack.getMinBufferSize(
            sampleRate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT
        ).coerceAtLeast(4096)

        val player = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(sampleRate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setBufferSizeInBytes(minBuffer * 2)
            .build()

        track = player
        runCatching { player.play() }
        try {
            var offset = 0
            while (offset < pcm.size && !cancelled) {
                val n = player.write(pcm, offset, pcm.size - offset)
                if (n <= 0) break
                offset += n
            }
            // write 只保证数据进了缓冲区，还得等它播完，否则句尾会被下一句截断
            val remainMs = (pcm.size - offset) * 1000L / sampleRate + 260L
            var waited = 0L
            while (waited < remainMs && !cancelled) {
                Thread.sleep(30)
                waited += 30
            }
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
        } finally {
            runCatching { player.stop() }
            runCatching { player.release() }
            if (track === player) track = null
        }
    }

    private companion object {
        const val TAG = "VitsTts"
        const val MODEL_DIR_NAME = "tts-vits-zh-aishell3"
        const val MODEL_ASSET = "$MODEL_DIR_NAME.zip"
        const val MODEL_ONNX = "vits-aishell3.int8.onnx"

        /** 缺任何一个都当没装好，宁可重新解压一次。 */
        val MODEL_FILES = listOf(MODEL_ONNX, "lexicon.txt", "tokens.txt")
    }
}
