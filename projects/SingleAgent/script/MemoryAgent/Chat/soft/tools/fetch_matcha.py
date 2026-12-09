"""下载 Matcha 中文 TTS：声学模型 + vocoder + 分词词典。

Matcha 是 flow-matching 一步推理，速度比 VITS/MeloTTS 快一个量级，
代价是只有单一女声（baker），且必须带一个 vocoder（mel → 波形）。

两个来源：
- 声学模型和词典：hf-mirror（github 上只是转发，HF 有同样的文件）
- vocoder：只有 GitHub release 有，直连能通；不通时自动换 gh-proxy 镜像

用法：
    python tools/fetch_matcha.py
    python tools/fetch_matcha.py --check
产物：
    tools/_dl/tts/tts-matcha-zh-baker/{model-steps-3.onnx,vocoder.onnx,lexicon.txt,tokens.txt,dict/...}
"""

import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TTS_DIR = os.path.join(ROOT, "tools", "_dl", "tts")

MODEL_REPO = "csukuangfj/matcha-icefall-zh-baker"
MODEL_MIRROR = "https://hf-mirror.com"
MODEL_NAME = "tts-matcha-zh-baker"
MODEL_FILES = [
    "model-steps-3.onnx",
    "lexicon.txt",
    "tokens.txt",
    "dict/jieba.dict.utf8",
    "dict/hmm_model.utf8",
    "dict/user.dict.utf8",
    "dict/idf.utf8",
    "dict/stop_words.utf8",
]

VOCODER_NAME = "vocoder.onnx"
VOCODER_URLS = [
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/vocoder-models/vocos-22khz-univ.onnx",
    "https://gh-proxy.com/https://github.com/k2-fsa/sherpa-onnx/releases/download/vocoder-models/vocos-22khz-univ.onnx",
]


def human(n: int) -> str:
    return f"{n / 1048576:.1f} MB"


def fetch(url: str, dest: str) -> None:
    part = dest + ".part"
    start = os.path.getsize(part) if os.path.exists(part) else 0
    req = urllib.request.Request(url)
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


def fetch_with_retry(urls, dest: str, attempts: int = 4) -> None:
    for i in range(attempts):
        url = urls[i % len(urls)]
        try:
            fetch(url, dest)
            return
        except Exception as e:
            if i == attempts - 1:
                raise
            wait = 5 * (i + 1)
            print(f"\n  下载失败（{e}），{wait}s 后换线路重试…")
            time.sleep(wait)


def main() -> int:
    model_dir = os.path.join(TTS_DIR, MODEL_NAME)

    if "--check" in sys.argv:
        print(f"model: {'ok' if os.path.isdir(model_dir) else 'missing'}  {model_dir}")
        return 0

    need = [n for n in MODEL_FILES if not os.path.exists(os.path.join(model_dir, n))]
    if need:
        os.makedirs(model_dir, exist_ok=True)
        print(f"从 hf-mirror 拉 Matcha 模型：{MODEL_REPO}")
        for name in need:
            dest = os.path.join(model_dir, name)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            fetch_with_retry(
                [f"{MODEL_MIRROR}/{MODEL_REPO}/resolve/main/{name}"], dest
            )

    vocoder = os.path.join(model_dir, VOCODER_NAME)
    if not os.path.exists(vocoder):
        os.makedirs(model_dir, exist_ok=True)
        print("下载 vocoder（GitHub release，直连优先，失败走 gh-proxy）")
        fetch_with_retry(VOCODER_URLS, vocoder)

    total = sum(
        os.path.getsize(os.path.join(base, n))
        for base, _dirs, names in os.walk(model_dir)
        for n in names
    )
    print(f"模型就绪：{model_dir}  合计 {human(total)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
