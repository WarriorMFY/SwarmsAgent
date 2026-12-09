"""从导出的音色样本里挑出 5 个彼此差异最大的人声。

听不到声音时，只能用可量化的声学指标代替耳朵：
  · F0 中位数   —— 音高，最直接区分男女、低沉/清亮
  · 语速        —— 同一句话念多久，决定"播音腔"还是"慢吞吞"
  · 频谱质心    —— 音色明亮度，越高越清脆
  · 能量        —— 响度

挑法用最远点采样（farthest point sampling）：先挑最靠近全体中心的当默认，
再每次挑"离已选集合最远"的，保证 5 个彼此不撞脸。

用法：
    python tools/pick_voices.py <样本目录> [要几个]
"""

import glob
import os
import sys
import wave

import numpy as np


def read_wav(path):
    with wave.open(path, "rb") as w:
        n, rate = w.getnframes(), w.getframerate()
        raw = w.readframes(n)
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return x, rate


def f0_median(x, rate):
    """自相关估基频，只看 60~400 Hz 的人声区间。"""
    if len(x) < rate // 10:
        return 0.0
    x = x - x.mean()
    win, hop = int(0.04 * rate), int(0.02 * rate)
    lo, hi = int(rate / 400), int(rate / 60)
    out = []
    for s in range(0, len(x) - win, hop):
        f = x[s:s + win]
        if np.dot(f, f) < 1e-3:
            continue
        ac = np.correlate(f, f, "full")[win - 1:]
        seg = ac[lo:hi]
        if seg.size == 0:
            continue
        idx = int(np.argmax(seg)) + lo
        if idx > 0:
            out.append(rate / idx)
    return float(np.median(out)) if out else 0.0


def centroid(x, rate):
    """频谱质心，反映音色亮度。"""
    seg = x[: min(len(x), rate * 2)]
    if seg.size == 0:
        return 0.0
    spec = np.abs(np.fft.rfft(seg))
    freqs = np.fft.rfftfreq(seg.size, 1 / rate)
    total = spec.sum()
    return float((spec * freqs).sum() / total) if total > 0 else 0.0


def main() -> int:
    folder = sys.argv[1] if len(sys.argv) > 1 else "voice_samples"
    pick = int(sys.argv[2]) if len(sys.argv) > 2 else 5

    files = sorted(glob.glob(os.path.join(folder, "spk_*.wav")))
    if not files:
        print(f"{folder} 里没有样本")
        return 1

    rows = []
    for f in files:
        sid = int(os.path.basename(f).split("_")[1])
        try:
            x, rate = read_wav(f)
        except Exception as e:
            print(f"跳过 {f}: {e}")
            continue
        if x.size == 0:
            continue
        dur = x.size / rate
        rows.append({
            "id": sid,
            "file": f,
            "rate": rate,
            "dur": dur,
            "f0": f0_median(x, rate),
            "cent": centroid(x, rate),
            "rms": float(np.sqrt((x ** 2).mean())),
        })

    rows = [r for r in rows if r["f0"] > 0]
    if not rows:
        print("没有可用样本")
        return 1

    rates = sorted({r["rate"] for r in rows})
    print(f"样本 {len(rows)} 个，采样率 {rates}")
    print(f"{'id':>4} {'F0(Hz)':>8} {'时长(s)':>8} {'质心(Hz)':>9} {'RMS':>7}")
    for r in rows:
        print(f"{r['id']:>4} {r['f0']:>8.1f} {r['dur']:>8.2f} {r['cent']:>9.0f} {r['rms']:>7.4f}")

    # ---- 按音高分位取锚点，并强制最小音高间距 ----
    # 直接做“差异最大”会选到两个 F0 只差几 Hz 的人，听感上撞车；
    # 改成按 F0 分位数铺开，同时要求任意两个候选的音高至少差 span*10%。
    f0s = np.array([r["f0"] for r in rows])
    span = float(f0s.max() - f0s.min())
    anchors = np.quantile(f0s, np.linspace(0.1, 0.9, pick))
    min_gap = span * 0.10

    chosen, used = [], set()
    for anchor in anchors:
        for r in sorted(rows, key=lambda r: abs(r["f0"] - anchor)):
            if r["id"] in used:
                continue
            if any(abs(r["f0"] - c["f0"]) < min_gap for c in chosen):
                continue
            chosen.append(r)
            used.add(r["id"])
            break

    sel = sorted(chosen, key=lambda r: r["f0"])

    # 默认播报员：音高偏中高（中文播报多为女声）、语速稳、频谱亮
    default = min(sel, key=lambda r: (
        abs(r["f0"] - 235) / 235 * 3.0
        + abs(r["dur"] - 3.1) / 3.1
        - r["cent"] / 1200.0
    ))

    print("\n== 建议的 %d 个音色 ==" % len(sel))
    for r in sel:
        tag = "  <- 默认（播报员）" if r["id"] == default["id"] else ""
        print(f"  id={r['id']:>3}  F0={r['f0']:.0f}Hz  时长={r['dur']:.2f}s  "
              f"质心={r['cent']:.0f}Hz{tag}")

    print("\nKotlin 常量：")
    print("    val VOICES = listOf(" + ", ".join(str(r["id"]) for r in sel) + ")")
    print(f"    val DEFAULT_VOICE = {default['id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
