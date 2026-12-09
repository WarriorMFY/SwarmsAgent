"""把流式识别模型（Paraformer）打成 assets 里的 zip，和 TTS / Vosk 同一套分发方式。

int8 量化后的 onnx 熵很高，压缩率接近 1，所以用 ZIP_STORED：
打包快、首启解压也快；APK 里 assets 本来也不再压一遍（见 build.gradle 的 noCompress）。

用法：
    python tools/pack_asr.py
产物：
    app/src/main/assets/paraformer-streaming-zh.zip
"""

import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tools", "_dl", "asr", "sherpa-onnx-streaming-paraformer-zh")
NAME = "paraformer-streaming-zh"
DST = os.path.join(ROOT, "app", "src", "main", "assets", NAME + ".zip")

# 推理只要 encoder/decoder 和词表；test_wavs 之类没必要带
KEEP = ["encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt"]


def main() -> int:
    if not os.path.isdir(SRC):
        print(f"没找到模型目录：{SRC}（先跑 python tools/fetch_asr.py）")
        return 1

    missing = [n for n in KEEP if not os.path.exists(os.path.join(SRC, n))]
    if missing:
        print(f"模型文件不全，缺：{', '.join(missing)}")
        return 1

    os.makedirs(os.path.dirname(DST), exist_ok=True)
    raw = 0
    with zipfile.ZipFile(DST, "w", zipfile.ZIP_STORED) as zf:
        for name in KEEP:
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
