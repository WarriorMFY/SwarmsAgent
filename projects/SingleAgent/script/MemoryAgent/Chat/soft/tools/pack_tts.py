"""把中文 TTS 模型（Matcha zh-baker）打成 assets 里的 zip（和 Vosk / Paraformer 同样的分发方式）。

模型不打进 APK 的话，用户装完手里只有「缺少中文语音包」—— 国产 ROM 上系统 TTS
经常没有中文数据。首次启动由 App 自己解压到内部存储。

Matcha 由两块组成：声学模型（model-steps-3.onnx）和 vocoder（vocoder.onnx），缺一个都跑不了。
int8 量化后的 onnx 熵很高，压缩率接近 1，所以用 ZIP_STORED：打包快、首启解压也快。

用法：
    python tools/pack_tts.py
产物：
    app/src/main/assets/tts-matcha-zh-baker.zip
"""

import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tools", "_dl", "tts", "tts-matcha-zh-baker")
NAME = "tts-matcha-zh-baker"
DST = os.path.join(ROOT, "app", "src", "main", "assets", NAME + ".zip")

# 训练权重和规则 fst 用不上：推理只要声学模型 + vocoder + 词典
KEEP = {
    "model-steps-3.onnx",
    "vocoder.onnx",
    "lexicon.txt",
    "tokens.txt",
    # cppjieba 词典：缺了会退化成逐字念
    "dict/jieba.dict.utf8",
    "dict/hmm_model.utf8",
    "dict/user.dict.utf8",
    "dict/idf.utf8",
    "dict/stop_words.utf8",
}


def main() -> int:
    if not os.path.isdir(SRC):
        print(f"没找到模型目录：{SRC}（先跑 python tools/fetch_tts.py）")
        return 1

    missing = [n for n in KEEP if not os.path.exists(os.path.join(SRC, n))]
    if missing:
        print(f"模型文件不全，缺：{', '.join(missing)}")
        return 1

    os.makedirs(os.path.dirname(DST), exist_ok=True)
    raw = 0
    with zipfile.ZipFile(DST, "w", zipfile.ZIP_STORED) as zf:
        for name in sorted(KEEP):
            full = os.path.join(SRC, name)
            zf.write(full, name)
            raw += os.path.getsize(full)

    packed = os.path.getsize(DST)
    print(f"打包完成：{len(KEEP)} 个文件")
    print(f"  原始 {raw / 1048576:.1f} MB -> 压缩 {packed / 1048576:.1f} MB")
    print(f"  产物 {DST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
