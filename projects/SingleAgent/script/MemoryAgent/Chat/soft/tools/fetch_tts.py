"""下载端内离线 TTS 需要的两个东西：sherpa-onnx 引擎（AAR）和中文 MeloTTS 模型。

为什么不依赖系统 TTS：国产 ROM 上常见「有 TextToSpeech 但没有中文语音包」，
setLanguage 返回 LANG_MISSING_DATA，用户听到的就是「缺少中文语音包，只能用文字回答」。
模型随包分发才能保证装完就能说话。

v0.4 起从 vits-zh-aishell3 换成 MeloTTS（vits-melo-tts-zh_en）：
aishell3 是朗读语料，怎么挑说话人都是播报腔；MeloTTS 22.05kHz、中英混读自然，
听感明显更接近真人。代价是要带一份 jieba 分词词典（模型按词而不是按字断句）。

用法：
    python tools/fetch_tts.py            # 下载 + 解包
    python tools/fetch_tts.py --check    # 只看现状
"""

import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DL = os.path.join(ROOT, "tools", "_dl")
TTS_DIR = os.path.join(DL, "tts")

AAR_NAME = "sherpa-onnx-2.0.3.aar"
AAR_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.3/{AAR_NAME}"

# 模型走 hf-mirror：github.com 在这台机器上 DNS 被污染，直连拉不动
MODEL_REPO = "csukuangfj/vits-melo-tts-zh_en"
MODEL_MIRROR = "https://hf-mirror.com"
MODEL_FILES = [
    "model.int8.onnx",  # int8 量化版 51MB；fp32 要 160MB+，没必要
    "lexicon.txt",
    "tokens.txt",
    "date.fst",
    "number.fst",
    "phone.fst",
    "new_heteronym.fst",
    # cppjieba 词典：MeloTTS 先分词再查 lexicon，缺了会退化成逐字念、断句很怪
    "dict/jieba.dict.utf8",
    "dict/hmm_model.utf8",
    "dict/user.dict.utf8",
    "dict/idf.utf8",
    "dict/stop_words.utf8",
]
MODEL_NAME = "tts-melo-zh-en"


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


def fetch_with_retry(url: str, dest: str, attempts: int = 5) -> None:
    """hf-mirror 会按 IP 限流（HTTP 429）：退避几秒再从 .part 续传。"""
    for i in range(attempts):
        try:
            fetch(url, dest)
            return
        except Exception as e:
            if i == attempts - 1:
                raise
            wait = 5 * (i + 1)
            print(f"\n  下载失败（{e}），{wait}s 后重试…")
            time.sleep(wait)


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

    # 判断“模型是否齐全”要看所有文件：只查第一个会漏掉上次被限流打断的剩余文件
    need = [n for n in MODEL_FILES if not os.path.exists(os.path.join(model_dir, n))]
    if need:
        os.makedirs(model_dir, exist_ok=True)
        print(f"从 hf-mirror 拉中文模型：{MODEL_REPO}")
        for name in need:
            dest = os.path.join(model_dir, name)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            fetch_with_retry(f"{MODEL_MIRROR}/{MODEL_REPO}/resolve/main/{name}", dest)

    total = 0
    for base, _dirs, names in os.walk(model_dir):
        for n in names:
            total += os.path.getsize(os.path.join(base, n))
    print(f"模型就绪：{model_dir}  合计 {human(total)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
