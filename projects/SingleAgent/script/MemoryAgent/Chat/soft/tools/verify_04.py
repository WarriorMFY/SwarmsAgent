"""v0.4 模型自检：在 PC 上用同一个 sherpa-onnx 引擎验证两个新模型能不能加载。

Android 上的 AAR 和 Python 包是同一份 C++ 引擎，所以在 PC 上跑通基本等价于
App 里能跑通；改动模型路径 / 词典 / 采样率之后先跑这个，比装 APK 快得多。

用法：
    python tools/verify_04.py
"""

import os
import sys
import time
import wave

import numpy as np
import sherpa_onnx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TTS_DIR = os.path.join(ROOT, "tools", "_dl", "tts", "tts-matcha-zh-baker")
ASR_DIR = os.path.join(ROOT, "tools", "_dl", "asr", "sherpa-onnx-streaming-paraformer-zh")
OUT_WAV = os.path.join(ROOT, "tools", "_dl", "melo-check.wav")

TTS_TEXT = "你好，我是新的语音助手，现在说话是不是自然一些了？"


def check_tts() -> str:
    config = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
                acoustic_model=os.path.join(TTS_DIR, "model-steps-3.onnx"),
                vocoder=os.path.join(TTS_DIR, "vocoder.onnx"),
                lexicon=os.path.join(TTS_DIR, "lexicon.txt"),
                tokens=os.path.join(TTS_DIR, "tokens.txt"),
                dict_dir=os.path.join(TTS_DIR, "dict"),
            ),
            num_threads=4,
            provider="cpu",
        ),
        max_num_sentences=4,
    )
    tts = sherpa_onnx.OfflineTts(config)
    started = time.time()
    audio = tts.generate(TTS_TEXT, sid=0, speed=1.0)
    cost = time.time() - started
    samples, sample_rate = audio.samples, audio.sample_rate
    if not samples:
        raise RuntimeError("TTS 没有输出音频")
    duration = len(samples) / sample_rate
    sherpa_onnx.write_wave(OUT_WAV, samples, sample_rate)
    print(
        f"[TTS] ok  {sample_rate}Hz  {duration:.2f}s audio  "
        f"合成 {cost:.2f}s  RTF={cost / duration:.2f}  -> {OUT_WAV}"
    )
    return OUT_WAV


def read_wav_16bit(path: str):
    """sherpa-onnx 2.0.3 的 Python 包没有 read_wave，自己用标准库读。"""
    with wave.open(path, "rb") as f:
        sample_rate = f.getframerate()
        raw = f.readframes(f.getnframes())
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return pcm, sample_rate


def check_asr(wav: str) -> None:
    samples, sample_rate = read_wav_16bit(wav)
    print(f"[ASR] 输入 {sample_rate}Hz  {len(samples) / sample_rate:.2f}s")
    if sample_rate != 16000:
        # Paraformer 训练在 16k，TTS 输出 22.05k，先线性重采样再喂
        n = int(len(samples) * 16000 / sample_rate)
        samples = np.interp(
            np.linspace(0, len(samples) - 1, n), np.arange(len(samples)), samples
        ).astype(np.float32)
        sample_rate = 16000
    # 留一份 16k 单声道给 adb push 用（App 的 debugListen 只收 16k WAV）
    sherpa_onnx.write_wave(os.path.join(ROOT, "tools", "_dl", "melo-check-16k.wav"),
                           samples, sample_rate)
    recognizer = sherpa_onnx.OnlineRecognizer.from_paraformer(
        encoder=os.path.join(ASR_DIR, "encoder.int8.onnx"),
        decoder=os.path.join(ASR_DIR, "decoder.int8.onnx"),
        tokens=os.path.join(ASR_DIR, "tokens.txt"),
        num_threads=2,
        sample_rate=sample_rate,
        decoding_method="greedy_search",
        enable_endpoint_detection=True,
    )
    stream = recognizer.create_stream()
    stream.accept_waveform(sample_rate, samples)
    stream.input_finished()
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    print(f"[ASR] ok  «{recognizer.get_result(stream)}»")


def main() -> int:
    # Windows 控制台默认 gbk，中文输出容易炸
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    wav = check_tts()
    check_asr(wav)
    print("两个模型都能加载，v0.4 模型配置验证通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
