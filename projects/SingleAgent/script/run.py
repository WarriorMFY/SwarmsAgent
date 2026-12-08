"""单次 LLM 调用：改 INSTRUCTION → 运行 → 打印 输入指令 / 推理过程 / 结果。

    python run.py            直接跑
    python run.py --dry-run  只看发出去的字节，不调用
"""

import os
import sys
from pathlib import Path

# ═══════════ 一键编辑区 ═══════════

INSTRUCTION = "你知道我是谁吗"

MODEL = "deepseek-flash"
TEMPERATURE = 0.0
MAX_TOKENS = 4096

# ═════════════════════════════════


def load_env():
    from dotenv import load_dotenv

    for base in Path(__file__).resolve().parents:
        for f in (base / ".env", base / "doc" / ".env"):
            if f.is_file():
                return load_dotenv(f)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_env()

    from swarms.utils.litellm_wrapper import LiteLLM

    prompt = INSTRUCTION.strip()
    model = os.getenv("SA_MODEL") or MODEL
    temperature = float(os.getenv("SA_TEMPERATURE", TEMPERATURE))
    print(f"[model] {model}   [temperature] {temperature}   [max_tokens] {MAX_TOKENS}   [指令] {len(prompt)} 字")

    if "--dry-run" in sys.argv:
        print(f"\n=== 输入指令 ===\n{prompt}")
        return 0

    llm = LiteLLM(model_name=model, temperature=temperature, max_tokens=MAX_TOKENS, return_all=True)
    try:
        msg = llm.run(messages=[{"role": "user", "content": prompt}])["choices"][0]["message"]
    except Exception as exc:
        sys.exit(f"调用失败：{type(exc).__name__}: {exc}")

    def get(*keys):
        return next((str(msg[k]) for k in keys if msg.get(k)), "")

    u = llm.usage
    print(f"\n=== 输入指令 ===\n{prompt}")
    print(f"\n=== 推理过程 ===\n{get('reasoning_content', 'reasoning') or '（无）'}")
    print(f"\n=== 结果 ===\n{get('content') or '（空）'}")
    print(f"\n=== 用量 ===\nin={u['input_tokens']} out={u['output_tokens']} cached={u['cached_tokens']} reasoning={u['reasoning_tokens']} total={u['total_tokens']}")


if __name__ == "__main__":
    main()
