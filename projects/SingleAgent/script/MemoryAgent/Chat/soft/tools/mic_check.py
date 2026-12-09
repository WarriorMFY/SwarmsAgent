"""宿主麦克风自检：录 N 秒，按 0.5 秒打印电平。

用来区分"麦克风本身没声音"和"模拟器没把声音转发进去"。
用法: python mic_check.py [秒数]
"""
import sys

import numpy as np
import sounddevice as sd

duration = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
rate = 16000
chunk = rate // 2

try:
    dev = sd.query_devices(kind="input")
    print("默认输入设备:", dev["name"], "| 通道上限:", dev["max_input_channels"], flush=True)
except Exception as exc:  # noqa: BLE001
    print("找不到输入设备:", exc, flush=True)
    sys.exit(1)

peak_all = 0
try:
    with sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=chunk) as stream:
        for _ in range(int(duration * 2)):
            block, _overflow = stream.read(chunk)
            samples = block.reshape(-1).astype(np.int32)
            peak = int(np.abs(samples).max())
            rms = float(np.sqrt((samples.astype(np.float64) ** 2).mean()))
            peak_all = max(peak_all, peak)
            print(f"peak={peak:<6} rms={rms:6.1f}", flush=True)
except Exception as exc:  # noqa: BLE001
    print("录音失败:", exc, flush=True)
    sys.exit(1)

print(f"全程最大 peak={peak_all} -> {'有声音' if peak_all > 300 else '基本静音'}", flush=True)
