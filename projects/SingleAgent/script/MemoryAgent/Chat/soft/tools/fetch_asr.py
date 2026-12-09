"""下载端内流式语音识别模型（sherpa-onnx streaming Paraformer 中文）。

和 Vosk 那条路的区别：Paraformer 是端到端模型，口语句子的字错率明显低于
vosk-model-small-cn；代价是模型大（int8 后 encoder 158MB + decoder 68MB）。

模型走 hf-mirror：github.com 在这台机器上 DNS 被污染，直连拉不动。

用法：
    python tools/fetch_asr.py            # 下载 + 解包
    python tools/fetch_asr.py --check    # 只看现状
产物：
    tools/_dl/asr/sherpa-onnx-streaming-paraformer-zh/{encoder.int8.onnx,decoder.int8.onnx,tokens.txt}
"""

import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASR_DIR = os.path.join(ROOT, "tools", "_dl", "asr")

MODEL_REPO = "csukuangfj/sherpa-onnx-streaming-paraformer-zh"
MODEL_MIRROR = "https://hf-mirror.com"
MODEL_FILES = [
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "tokens.txt",
]
MODEL_NAME = "sherpa-onnx-streaming-paraformer-zh"


def human(n: int) -> str:
    return f"{n / 1048576:.1f} MB"


def fetch(url: str, dest: str) -> None:
    """带断点续传的单文件下载；和 fetch_tts.py 同一套行为。"""
    part = dest + ".part"
    start = os.path.getsize(part) if os.path.exists(part) else 0
    req = urllib.request.Request(url)
    # hf-mirror 的 CDN 会拦掉默认的 Python-urllib UA
    req.add_header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
    if start:
        req.add_header("Range", f"bytes={start}-")
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0) + start
        mode = "ab" if start else "wb"
        got = start
        with open(part, mode) as fh:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                fh.write(chunk)
                got += len(chunk)
                pct = f"{got * 100 / total:5.1f}%" if total else "   ?%"
                print(f"\r  {os.path.basename(dest)}  {human(got)}  {pct}", end="", flush=True)
    print()
    os.replace(part, dest)


def main() -> int:
    model_dir = os.path.join(ASR_DIR, MODEL_NAME)

    if "--check" in sys.argv:
        print(f"model: {'ok' if os.path.isdir(model_dir) else 'missing'}  {model_dir}")
        return 0

    need = [n for n in MODEL_FILES if not os.path.exists(os.path.join(model_dir, n))]
    if need:
        os.makedirs(model_dir, exist_ok=True)
        print(f"从 hf-mirror 拉流式识别模型：{MODEL_REPO}")
        for name in need:
            fetch(f"{MODEL_MIRROR}/{MODEL_REPO}/resolve/main/{name}",
                  os.path.join(model_dir, name))

    total = sum(os.path.getsize(os.path.join(model_dir, n)) for n in MODEL_FILES)
    print(f"模型就绪：{model_dir}  合计 {human(total)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
