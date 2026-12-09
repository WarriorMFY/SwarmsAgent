"""把 Vosk 中文小模型打成 assets 里的 zip。

模型不打进 APK 的话，用户装完 App 手里是没有模型的：/data/data 需要 root 才能写，
adb push 只适合开发机。所以模型以 zip 形式随包分发，首次启动由 App 自己解压到内部存储。

用法：
    python tools/pack_model.py
产物：
    app/src/main/assets/vosk-model-small-cn.zip
"""

import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tools", "_dl", "model", "vosk-model-small-cn")
DST = os.path.join(ROOT, "app", "src", "main", "assets", "vosk-model-small-cn.zip")

# 这些是 macOS 打 zip 时留下的垃圾，解压出来只会占地方
SKIP_NAMES = {".DS_Store", "__MACOSX"}


def should_skip(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return any(p in SKIP_NAMES for p in parts)


def main() -> int:
    if not os.path.isdir(SRC):
        print(f"没找到模型目录：{SRC}")
        return 1

    os.makedirs(os.path.dirname(DST), exist_ok=True)
    files = 0
    raw = 0
    with zipfile.ZipFile(DST, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for base, dirs, names in os.walk(SRC):
            dirs[:] = [d for d in dirs if d not in SKIP_NAMES]
            for name in sorted(names):
                if name in SKIP_NAMES:
                    continue
                full = os.path.join(base, name)
                rel = os.path.relpath(full, SRC)
                if should_skip(rel):
                    continue
                # 模型里的相对路径就是 Vosk 要的布局，解压时按同名还原
                zf.write(full, rel.replace("\\", "/"))
                files += 1
                raw += os.path.getsize(full)

    packed = os.path.getsize(DST)
    print(f"打包完成：{files} 个文件")
    print(f"  原始 {raw / 1048576:.1f} MB -> 压缩 {packed / 1048576:.1f} MB")
    print(f"  产物 {DST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
