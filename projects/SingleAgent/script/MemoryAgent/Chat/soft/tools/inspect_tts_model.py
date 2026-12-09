"""读 sherpa-onnx 导出模型的内嵌元数据（不用装 onnx 包）。

VITS 多说话人模型会在 metadata_props 里写明 n_speakers / model_type /
sample_rate，这个比翻文档可靠——它就是打包进 APK 的那份文件本身。

用法：
    python tools/inspect_tts_model.py tools/_dl/tts/vits-zh-aishell3/vits-aishell3.int8.onnx
"""

import sys

# onnx.ModelProto 里 metadata_props 是 field 14
METADATA_FIELD = 14


def read_varint(data, i):
    shift = val = 0
    while True:
        b = data[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, i
        shift += 7


def walk(data):
    """按 wire type 拆 protobuf 顶层字段。"""
    i = 0
    n = len(data)
    while i < n:
        tag, i = read_varint(data, i)
        fnum, wt = tag >> 3, tag & 7
        if wt == 0:                      # varint
            val, i = read_varint(data, i)
        elif wt == 2:                    # length-delimited
            ln, i = read_varint(data, i)
            val = data[i:i + ln]
            i += ln
        elif wt == 5:                    # 32-bit
            val = data[i:i + 4]
            i += 4
        elif wt == 1:                    # 64-bit
            val = data[i:i + 8]
            i += 8
        else:
            return
        yield fnum, wt, val


def main() -> int:
    path = sys.argv[1]
    with open(path, "rb") as fh:
        data = fh.read()
    print(f"{path}  {len(data) / 1048576:.2f} MB")

    found = False
    for fnum, wt, val in walk(data):
        if fnum != METADATA_FIELD or wt != 2:
            continue
        # StringStringEntryProto: 1=key 2=value
        kv = {}
        for f, w, v in walk(val):
            if w == 2 and f in (1, 2):
                kv[f] = v.decode("utf-8", "replace")
        if 1 in kv:
            found = True
            print(f"  {kv[1]:24s} = {kv.get(2, '')}")

    if not found:
        print("  （没有 metadata_props，只能靠运行时 getNumSpeakers() 判断）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
