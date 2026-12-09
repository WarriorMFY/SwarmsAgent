"""核验 APK 里 native 库能否在目标 ABI 上运行。

重点看三件事：
  1. PT_LOAD 的 p_align —— Android 15+ 的 16KB page size 设备要求 >= 0x4000，
     只对齐到 4KB 的 .so 会「装得上但一跑就崩」。
  2. JNI 导出符号是否齐全，避免运行时 UnsatisfiedLinkError。
  3. 依赖的其他 .so 是否都在包里。

用法：
    python tools/check_apk_libs.py dist/voiceagent-0.2.0-arm64.apk arm64-v8a
"""

import struct
import sys
import zipfile

REQUIRED_SYMS = [
    "Java_com_k2fsa_sherpa_onnx_OfflineTts_newFromFile",
    "Java_com_k2fsa_sherpa_onnx_OfflineTts_generateImpl",
    "Java_com_k2fsa_sherpa_onnx_OfflineTts_delete",
]


def load_aligns(data):
    """返回所有 PT_LOAD 段的 p_align。"""
    if len(data) < 64 or data[:4] != b"\x7fELF":
        return None
    is64 = data[4] == 2
    if is64:
        e_phoff, = struct.unpack_from("<Q", data, 0x20)
        e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x36)
    else:
        e_phoff, = struct.unpack_from("<I", data, 0x1C)
        e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    out = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, = struct.unpack_from("<I", data, off)
        if p_type != 1:  # 只看 PT_LOAD
            continue
        p_align, = struct.unpack_from("<Q" if is64 else "<I", data,
                                      off + (0x30 if is64 else 0x18))
        out.append(p_align)
    return out


def needed_libs(data):
    """解析 DT_NEEDED，拿到这个 .so 在运行时要加载的其他库。"""
    if data[:4] != b"\x7fELF":
        return []
    is64 = data[4] == 2
    if is64:
        e_phoff, = struct.unpack_from("<Q", data, 0x20)
        e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x36)
    else:
        e_phoff, = struct.unpack_from("<I", data, 0x1C)
        e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)

    loads, dyn = [], None
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, = struct.unpack_from("<I", data, off)
        if is64:
            # ELF64 program header: p_offset@0x08  p_vaddr@0x10  p_filesz@0x20
            p_offset, = struct.unpack_from("<Q", data, off + 0x08)
            p_vaddr, = struct.unpack_from("<Q", data, off + 0x10)
            p_filesz, = struct.unpack_from("<Q", data, off + 0x20)
        else:
            # ELF32: p_offset@0x04  p_vaddr@0x08  p_filesz@0x10
            p_offset, = struct.unpack_from("<I", data, off + 0x04)
            p_vaddr, = struct.unpack_from("<I", data, off + 0x08)
            p_filesz, = struct.unpack_from("<I", data, off + 0x10)
        if p_type == 1:      # PT_LOAD
            loads.append((p_vaddr, p_offset, p_filesz))
        elif p_type == 2:    # PT_DYNAMIC
            dyn = (p_offset, p_filesz)
    if not dyn:
        return []

    def v2o(vaddr):
        for v, o, sz in loads:
            if v <= vaddr < v + sz:
                return o + (vaddr - v)
        return None

    entsize = 16 if is64 else 8
    fmt = "<qQ" if is64 else "<iI"
    strtab, offs = None, []
    off, size = dyn
    i = 0
    while i < size:
        d_tag, d_val = struct.unpack_from(fmt, data, off + i)
        if d_tag == 0:        # DT_NULL
            break
        if d_tag == 5:        # DT_STRTAB
            strtab = v2o(d_val)
        elif d_tag == 1:      # DT_NEEDED
            offs.append(d_val)
        i += entsize

    if strtab is None:
        return []
    out = []
    for o in offs:
        end = data.find(b"\x00", strtab + o)
        if end > 0:
            out.append(data[strtab + o:end].decode("ascii", "replace"))
    return out


def main() -> int:
    apk = sys.argv[1] if len(sys.argv) > 1 else "dist/voiceagent-0.2.0-arm64.apk"
    abi = sys.argv[2] if len(sys.argv) > 2 else "arm64-v8a"

    z = zipfile.ZipFile(apk)
    names = sorted(n for n in z.namelist() if n.startswith(f"lib/{abi}/"))
    if not names:
        print(f"{apk} 里没有 lib/{abi}/")
        return 1

    print(f"== {apk}  lib/{abi}/ ==")
    small = []
    for n in names:
        data = z.read(n)
        aligns = load_aligns(data)
        if not aligns:
            print(f"  {n.split('/')[-1]:44s} 非 ELF，跳过")
            continue
        mn = min(aligns)
        if mn < 0x4000:
            small.append(n.split("/")[-1])
        print(f"  {n.split('/')[-1]:44s} {len(data)/1048576:6.2f} MB  "
              f"p_align=0x{mn:x}  {'OK 16KB' if mn >= 0x4000 else '!! 仅 4KB'}")

    print("\nJNI 符号:")
    inner = {}
    for n in names:
        if not n.endswith("sherpa-onnx-jni.so"):
            continue
        syms = {s.decode() for s in z.read(n).split(b"\x00")
                if s.startswith(b"Java_com_k2fsa_sherpa_onnx_")}
        print(f"  共 {len(syms)} 个导出符号")
        for s in sorted(syms):
            if any(k in s for k in ("OfflineTts", "OfflineTtsConfig", "GeneratedAudio", "Wave")):
                print(f"    {s}")
        inner = syms
    miss = [s for s in REQUIRED_SYMS if s not in inner]
    if inner and miss:
        print(f"  !! 缺关键符号: {miss}")
    elif inner:
        print("  关键符号齐全")

    print("\n运行时依赖（DT_NEEDED）:")
    in_pack = {n.split("/")[-1] for n in names}
    system = {"libc.so", "libm.so", "libdl.so", "liblog.so", "libandroid.so",
              "libz.so", "libstdc++.so", "ld-android.so", "libjnigraphics.so"}
    missing = []
    for n in names:
        deps = needed_libs(z.read(n))
        if not deps:
            continue
        short = n.split("/")[-1]
        need_here = [d for d in deps if d not in in_pack and d not in system]
        print(f"  {short:32s} -> {', '.join(deps) or '无'}")
        for d in need_here:
            missing.append((short, d))
    if missing:
        print(f"  !! 包内缺失依赖: {missing}")
    else:
        print("  依赖全部满足（包内自带或系统提供）")

    print("\n结论:", "全部满足 16KB page size" if not small
          else f"以下库仅 4KB 对齐（16KB 设备上会崩）: {small}")
    return 0 if not small else 2


if __name__ == "__main__":
    sys.exit(main())
