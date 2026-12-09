"""把 WAV 从扬声器放出来（满幅播放），用来"假装对着麦克风说话"。

用法: python play_wav.py 文件.wav [输出设备序号]
设备序号见 sounddevice.query_devices()，不传则用系统默认输出。
"""
import sys
import wave

import numpy as np
import sounddevice as sd

path = sys.argv[1]
device = int(sys.argv[2]) if len(sys.argv) > 2 else None
with wave.open(path, "rb") as wf:
    rate = wf.getframerate()
    channels = wf.getnchannels()
    frames = wf.readframes(wf.getnframes())

data = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
if channels > 1:
    data = data.reshape(-1, channels)
peak = float(np.abs(data).max()) or 1.0
data = data / peak * 0.95  # 归一化，尽量让麦克风听清

print(f"播放 {path} | 设备 {device} | {rate}Hz | {channels}ch | {len(data) / rate:.1f}s", flush=True)
sd.play(data, samplerate=rate, device=device)
sd.wait()
print("播放结束", flush=True)
