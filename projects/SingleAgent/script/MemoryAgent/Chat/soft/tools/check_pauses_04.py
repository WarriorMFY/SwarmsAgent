"""量化 MeloTTS 在标点处的停顿，用来定位“逗号/问号间隔太长”的来源。

三种可能：
1. 句间静音（silence_scale，sherpa 在切出来的句子之间补的静音）
2. 模型韵律（MeloTTS 在逗号处本来就会停）
3. 文本前端（标点被 rule.fst 拆成了额外 token）

用法：
    python tools/check_pauses_04.py
"""

import os
import sys

import numpy as np
import sherpa_onnx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TTS_DIR = os.path.join(ROOT, "tools", "_dl", "tts", "tts-melo-zh-en")
TEXT = "你好，我是新的语音助手，现在说话是不是自然一些了？"
# 真实回答的形态：用户抱怨的就是这种带逗号 + 中间问号的句子
TEXT2 = "你好，听起来挺自然的。你是新助手的话，我该怎么称呼你？"


def make_tts(silence_scale: float):
    config = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=os.path.join(TTS_DIR, "model.int8.onnx"),
                lexicon=os.path.join(TTS_DIR, "lexicon.txt"),
                tokens=os.path.join(TTS_DIR, "tokens.txt"),
                dict_dir=os.path.join(TTS_DIR, "dict"),
            ),
            num_threads=4,
            provider="cpu",
        ),
        rule_fsts=",".join(
            os.path.join(TTS_DIR, f) for f in ("number.fst", "date.fst", "phone.fst")
        ),
        max_num_sentences=4,
        silence_scale=silence_scale,
    )
    return sherpa_onnx.OfflineTts(config)


def silence_runs(samples: np.ndarray, sample_rate: int, thresh=0.012, min_ms=60):
    """按 10ms 帧算 RMS，返回所有够长的静音段：(开始毫秒, 时长毫秒)。"""
    frame = int(sample_rate * 0.01)
    n = len(samples) // frame
    frames = samples[: n * frame].reshape(n, frame)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    quiet = rms < thresh
    runs = []
    start = None
    for i, q in enumerate(quiet):
        if q and start is None:
            start = i
        elif not q and start is not None:
            dur = (i - start) * 10
            if dur >= min_ms:
                runs.append((start * 10, dur))
            start = None
    if start is not None:
        dur = (n - start) * 10
        if dur >= min_ms:
            runs.append((start * 10, dur))
    return runs


def report(name: str, audio) -> None:
    samples = np.asarray(audio.samples, dtype=np.float32)
    runs = silence_runs(samples, audio.sample_rate)
    total = len(samples) / audio.sample_rate
    print(f"{name}: total={total:.2f}s pauses={len(runs)}")
    for at_ms, dur_ms in runs:
        print(f"    pause@{at_ms / 1000:.2f}s = {dur_ms}ms")


def main() -> int:
    for scale in (0.2, 0.0):
        tts = make_tts(scale)
        report(f"silence_scale={scale}", tts.generate(TEXT, sid=0, speed=1.0))

    tts = make_tts(0.2)
    variants = [
        ("comma->dunhao", TEXT.replace("，", "、")),
        ("comma-removed", TEXT.replace("，", "")),
        ("comma->short", TEXT.replace("，", ",")),
    ]
    for name, text in variants:
        report(name, tts.generate(text, sid=0, speed=1.0))

    # 两句连读 + 中间问号：看切句之后间隔会不会进一步变长
    print("\n--- 多句回答 ---")
    report("answer-raw", tts.generate(TEXT2, sid=0, speed=1.0))
    report("answer-dunhao", tts.generate(TEXT2.replace("，", "、"), sid=0, speed=1.0))
    report("answer-no-comma", tts.generate(TEXT2.replace("，", ""), sid=0, speed=1.0))
    report(
        "answer-comma2douhao",
        tts.generate(TEXT2.replace("，", "。"), sid=0, speed=1.0),
    )

    # 句号/问号要“压到一半”：只能换一个停顿更短的标点。
    # 用同一句话里夹一个符号，测它在中段造成的停顿。
    print("\n--- 各标点的中段停顿 ---")
    base = "我觉得这样挺好{}你看看行不行"
    for c in ["。", "？", "，", "、", "；", "：", "…", " ", "", ",", ".", "!", "?"]:
        text = base.format(c)
        audio = tts.generate(text, sid=0, speed=1.0)
        runs = silence_runs(np.asarray(audio.samples, dtype=np.float32), audio.sample_rate)
        mid = [d for (at, d) in runs if 300 < at < 3000]
        label = "<none>" if c == "" else ("<space>" if c == " " else c)
        print(f"    {label!r:>10} -> mid pause {max(mid) if mid else 0}ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
