package com.swarmflow.voiceagent.voice

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.os.Handler
import android.os.Looper
import android.util.Log
import com.k2fsa.sherpa.onnx.GeneratedAudio
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.OfflineTtsConfig
import com.k2fsa.sherpa.onnx.OfflineTtsMatchaModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig
import java.io.File
import java.io.FileOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.zip.ZipInputStream
import kotlin.math.sqrt

/**
 * 端内离线语音播报（sherpa-onnx + Matcha 中文 baker 模型）。
 *
 * 存在的理由：国产 ROM 上非常常见「有 TextToSpeech 但没有中文语音包」，
 * `setLanguage` 返回 LANG_MISSING_DATA，用户能听到的只有一句「缺少中文语音包」。
 * 把中文模型打进 APK，装完就能说话，不依赖系统、不依赖网络。
 *
 * 模型演进：v0.4 初版用 MeloTTS（自然但 RTF≈2，一句要等 9~11 秒才出声），
 * 换成 Matcha：flow-matching 一步推理，真机 RTF 接近 0.3，代价是只有单一女声。
 * vocoder 是单独一个 51MB 的 onnx（mel → 波形），必须和声学模型一起分发。
 *
 * 模型以 zip 形式随 APK 分发，首次启动解压到内部存储（外部目录在部分 ROM 上应用读不到）：
 *   /data/data/<包名>/files/[MODEL_DIR_NAME]
 *
 * 合成仍然不是流式的：每句独立 synthesize 再播放。为了减少“报幕感”，这里做了两层补偿：
 * 1) 队列里已经堆着的几句会拼成一段一起合成，避免每句都重新起调；
 * 2) AudioTrack 全程复用，并等播放头真正走完再取下一句，不再固定睡 260ms。
 */
class VitsTts(private val context: Context) : Speaker {

    override var onQueueDrained: (() -> Unit)? = null
    override var onUnavailable: (() -> Unit)? = null

    /** 播放中的实时电平：按播放头位置取波形算 RMS，界面拿它驱动声波。 */
    override var onLevel: ((Float) -> Unit)? = null

    private val main = Handler(Looper.getMainLooper())
    /** 待合成文本（上层一句一句塞进来）。 */
    private val queue = LinkedBlockingQueue<String>()
    /** 已合成待播放的音频：合成线程和播放线程之间的缓冲。 */
    private val pending = LinkedBlockingQueue<GeneratedAudio>()

    private var engine: OfflineTts? = null
    private var worker: Thread? = null
    private var player: Thread? = null
    private var track: AudioTrack? = null

    /** 合成线程正在跑；播放线程据此判断“后面还有没有内容”，避免提前报播完。 */
    @Volatile
    private var synthesizing = false

    /** 本轮已经合成了几段：用来决定“首段不合并、后续再拼”。 */
    @Volatile
    private var segments = 0

    @Volatile
    private var rate = 1.0f

    /** 当前音色对应的模型说话人编号。MeloTTS 是单说话人模型，固定 0。 */
    @Volatile
    private var speakerId = 0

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
        // 合成和播放拆成两条线程：播第 1 句时第 2 句已经在合成，
        // 否则每句之间都要干等一次 synthesize（真机 3~5s），听着就是大段空白
        worker = Thread({ synthLoop() }, "vits-tts-synth").apply {
            priority = Thread.NORM_PRIORITY - 1
            start()
        }
        player = Thread({ playLoop() }, "vits-tts-play").apply {
            priority = Thread.NORM_PRIORITY - 1
            start()
        }
    }

    override fun setRate(value: Float) {
        rate = value.coerceIn(0.6f, 1.4f)
    }

    /** MeloTTS 是单说话人模型，没有音色可选；设置页据此隐藏音色按钮。 */
    override val voiceCount: Int get() = 1

    /**
     * 切音色。[id] 是旧版本 [VoicePreset] 的下标，换模型后不再生效：
     * 仍然收下这个值（设置里存着旧下标），只是忽略。
     */
    override fun setVoice(id: Int) {
        speakerId = 0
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
        segments = 0
        queue.clear()
        pending.clear()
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
        pending.clear()
        runCatching { track?.pause() }
        runCatching { track?.flush() }
    }

    override fun shutdown() {
        running = false
        cancelled = true
        queue.clear()
        pending.clear()
        worker?.interrupt()
        worker = null
        player?.interrupt()
        player = null
        runCatching { track?.release() }
        track = null
        runCatching { engine?.release() }
        engine = null
    }

    /**
     * 合成线程：把队列里的文本合成成音频，放进 [pending] 等播放线程取。
     *
     * 文本里的标点原样保留（MeloTTS 在一个句号/问号处停 ~200ms，属于模型本身的韵律，
     * 之前试过删标点把停顿压短，但整体听着太赶，又改回了原样）。
     */
    private fun synthLoop() {
        while (running) {
            val text = try {
                queue.poll(80, TimeUnit.MILLISECONDS)
            } catch (e: InterruptedException) {
                return
            } ?: continue
            if (cancelled) continue

            val tts = ensureEngine()
            if (tts == null) {
                // 引擎起不来：别再耗着，交给上层按文字模式继续
                main.post { onUnavailable?.invoke() }
                return
            }
            // 第一段不合并：LLM 第一句要尽快出声，合并会把首字延迟拖到十几秒；
            // 从第二段起再拼（语调连贯，避免每句重新起调、句末降调）
            val merged = StringBuilder(text)
            if (segments > 0) {
                while (merged.length < MAX_MERGE_CHARS) {
                    val next = queue.peek() ?: break
                    if (merged.length + next.length + 1 > MAX_MERGE_CHARS) break
                    queue.poll()
                    merged.append(' ').append(next)
                }
            }
            val say = merged.toString()
            val started = System.currentTimeMillis()
            // 换过模型时旧 sid 可能越界，念之前对模型自报的人数再收一下
            val total = runCatching { tts.numSpeakers() }.getOrDefault(1)
            val sid = speakerId.coerceIn(0, (total - 1).coerceAtLeast(0))
            synthesizing = true
            try {
                val cost = runCatching { tts.generate(say, sid, rate) }
                    .onFailure { Log.e(TAG, "合成失败: $say", it) }
                    .getOrNull() ?: continue
                Log.i(
                    TAG,
                    "合成 ${System.currentTimeMillis() - started}ms  ${cost.samples.size} 点" +
                        "  ${cost.sampleRate}Hz  音色 $sid  «$say»",
                )
                if (!cancelled) {
                    pending.offer(cost)
                    segments++
                }
            } finally {
                synthesizing = false
            }
        }
    }

    /** 播放线程：pending 里有就播；空了且后面真没内容了，才通知上层重新开麦。 */
    private fun playLoop() {
        while (running) {
            val cost = try {
                pending.poll(80, TimeUnit.MILLISECONDS)
            } catch (e: InterruptedException) {
                return
            }
            if (cost != null) {
                if (!cancelled) play(cost.samples, cost.sampleRate)
                continue
            }
            // 合成线程可能正卡在 generate 里，这时 pending 空不代表播完了
            if (streamEnded && !cancelled && !synthesizing && pending.isEmpty()) {
                streamEnded = false
                main.post { onQueueDrained?.invoke() }
            }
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
                        matcha = OfflineTtsMatchaModelConfig(
                            acousticModel = "$dir/$ACOUSTIC_ONNX",
                            vocoder = "$dir/$VOCODER_ONNX",
                            lexicon = "$dir/lexicon.txt",
                            tokens = "$dir/tokens.txt",
                            // Matcha 同样先分词：缺 jieba 词典会退化成逐字念
                            dictDir = "$dir/dict",
                        ),
                        // flow-matching 一步推理，4 线程已经能跑到实时以内
                        numThreads = 4,
                        debug = false,
                        provider = "cpu",
                    ),
                    // 合并后的一段话可能含好几个句号，放开上限让 sherpa 自己切
                    maxNumSentences = 4,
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
        val player = ensureTrack(sampleRate) ?: return
        // 播放头是累计值：记下起点，等它走到 base + 写入量，才算这一句真的播完
        val base = player.playbackHeadPosition
        runCatching { player.play() }
        try {
            var offset = 0
            while (offset < pcm.size && !cancelled) {
                val n = player.write(pcm, offset, pcm.size - offset)
                if (n <= 0) break
                offset += n
            }
            val target = base + offset
            var waited = 0L
            while (!cancelled && player.playbackHeadPosition < target && waited < MAX_DRAIN_MS) {
                // 跟着播放头算电平，界面声波就能跟着声音起伏
                emitLevel(pcm, (player.playbackHeadPosition - base).coerceIn(0, pcm.size - 1))
                Thread.sleep(20)
                waited += 20
            }
            onLevel?.invoke(0f)
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
        }
        if (cancelled) runCatching { player.pause() }
    }

    /** 按播放头位置取一小段波形算电平，让界面声波跟着播放起伏。 */
    private fun emitLevel(pcm: ShortArray, position: Int) {
        val end = (position + LEVEL_WINDOW).coerceAtMost(pcm.size)
        if (end <= position) return
        var sum = 0.0
        for (i in position until end) {
            val v = pcm[i] / 32768f
            sum += v * v
        }
        val rms = sqrt(sum / (end - position))
        onLevel?.invoke((rms * 8f).toFloat().coerceIn(0f, 1f))
    }

    /**
     * 复用同一个 AudioTrack：每句重建有几十毫秒的启播开销，句间听起来就是一下一下的。
     * 只有采样率变了（换模型）才重建。
     */
    private fun ensureTrack(sampleRate: Int): AudioTrack? {
        track?.let {
            if (it.state == AudioTrack.STATE_INITIALIZED && it.sampleRate == sampleRate) return it
        }
        runCatching { track?.release() }
        track = null
        val minBuffer = AudioTrack.getMinBufferSize(
            sampleRate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT
        ).coerceAtLeast(4096)
        val created = AudioTrack.Builder()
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
            .setBufferSizeInBytes(minBuffer * 4)
            .build()
        if (created.state != AudioTrack.STATE_INITIALIZED) {
            runCatching { created.release() }
            return null
        }
        track = created
        return created
    }

    private companion object {
        const val TAG = "VitsTts"
        const val MODEL_DIR_NAME = "tts-matcha-zh-baker"
        const val MODEL_ASSET = "$MODEL_DIR_NAME.zip"
        const val ACOUSTIC_ONNX = "model-steps-3.onnx"
        const val VOCODER_ONNX = "vocoder.onnx"

        /** 一段话最多拼多少字再合成：太长首句要等，太短又回到逐句起调。 */
        const val MAX_MERGE_CHARS = 120

        /** 等播放头走完的上限，防止 AudioTrack 状态异常时把播报线程卡死。 */
        const val MAX_DRAIN_MS = 30_000L

        /** 电平滑动窗口（样本数）：约 23ms@44.1k，够算出当前响度又不至于滞后。 */
        const val LEVEL_WINDOW = 1024

        /** 缺任何一个都当没装好，宁可重新解压一次。 */
        val MODEL_FILES = listOf(
            ACOUSTIC_ONNX, VOCODER_ONNX, "lexicon.txt", "tokens.txt", "dict/jieba.dict.utf8",
        )
    }
}
