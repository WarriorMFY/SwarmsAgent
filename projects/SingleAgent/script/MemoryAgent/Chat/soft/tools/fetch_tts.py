"""下载端内离线 TTS 需要的两个东西：sherpa-onnx 引擎（AAR）和中文 VITS 模型。

为什么不依赖系统 TTS：国产 ROM 上常见「有 TextToSpeech 但没有中文语音包」，
setLanguage 返回 LANG_MISSING_DATA，用户听到的就是「缺少中文语音包，只能用文字回答」。
模型随包分发才能保证装完就能说话。

用法：
    python tools/fetch_tts.py            # 下载 + 解包
    python tools/fetch_tts.py --check    # 只看现状
"""

import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DL = os.path.join(ROOT, "tools", "_dl")
TTS_DIR = os.path.join(DL, "tts")

AAR_NAME = "sherpa-onnx-2.0.3.aar"
AAR_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.3/{AAR_NAME}"

# 模型走 hf-mirror：github.com 在这台机器上 DNS 被污染，直连拉不动
MODEL_REPO = "csukuangfj/vits-zh-aishell3"
MODEL_MIRROR = "https://hf-mirror.com"
MODEL_FILES = [
    "vits-aishell3.int8.onnx",  # int8 量化版，38MB；fp32 要 116MB，没必要
    "lexicon.txt",
    "tokens.txt",
    "date.fst",
    "number.fst",
    "phone.fst",
    "new_heteronym.fst",
]
MODEL_NAME = "vits-zh-aishell3"


def human(n: int) -> str:
    return f"{n / 1048576:.1f} MB"


def fetch(url: str, dest: str) -> None:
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
    os.makedirs(TTS_DIR, exist_ok=True)
    aar = os.path.join(DL, AAR_NAME)
    model_dir = os.path.join(TTS_DIR, MODEL_NAME)

    if "--check" in sys.argv:
        print(f"aar  : {'ok' if os.path.exists(aar) else 'missing'}  {aar}")
        print(f"model: {'ok' if os.path.isdir(model_dir) else 'missing'}  {model_dir}")
        return 0

    if "--model-only" in sys.argv:
        pass
    elif not os.path.exists(aar):
        print(f"下载引擎 AAR：{AAR_URL}")
        fetch(AAR_URL, aar)
    if os.path.exists(aar):
        print(f"引擎 AAR 就绪：{human(os.path.getsize(aar))}")

    if not os.path.exists(os.path.join(model_dir, MODEL_FILES[0])):
        os.makedirs(model_dir, exist_ok=True)
        print(f"从 hf-mirror 拉中文模型：{MODEL_REPO}")
        for name in MODEL_FILES:
            dest = os.path.join(model_dir, name)
            if os.path.exists(dest):
                continue
            fetch(f"{MODEL_MIRROR}/{MODEL_REPO}/resolve/main/{name}", dest)

    total = 0
    for base, _dirs, names in os.walk(model_dir):
        for n in names:
            total += os.path.getsize(os.path.join(base, n))
    print(f"模型就绪：{model_dir}  合计 {human(total)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
