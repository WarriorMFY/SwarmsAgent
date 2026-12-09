"""案例0：最简记忆。

每次调用都把整份 memory.md 当作 system 提示词（= 文档 36 行"相同的一段提示词 = 记忆"），
所有对话与结果按时间顺序递增追加回 memory.md。
不做截断，就是为了验证超窗后的行为。

    python agent.py
"""

import os
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
MEMORY = HERE / "memory.md"

MODEL = "deepseek-flash"
TEMPERATURE = 0.0
MAX_TOKENS = 4096
MAX_CONTEXT = 1_048_576  # deepseek-flash 上下文窗口（token），用于算百分比
TEMPLATE_TOKENS = 30  # 每次调用的固定模板开销（实测 ~29-30）
EXITS = {"exit", "quit", ":q"}


def load_env():
    from dotenv import load_dotenv

    for base in HERE.parents:
        for f in (base / ".env", base / "doc" / ".env"):
            if f.is_file():
                return load_dotenv(f)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_env()

    from swarms.utils.litellm_wrapper import LiteLLM

    model = os.getenv("SA_MODEL") or MODEL
    if not MEMORY.exists():
        MEMORY.write_text("# 记忆\n\n", encoding="utf-8")

    llm = LiteLLM(model_name=model, temperature=TEMPERATURE, max_tokens=MAX_TOKENS, return_all=True)
    print(f"[model] {model}   [memory] {MEMORY.name}   (直接输入回车发送，exit 退出)")

    def estimate(text: str) -> int:
        """本地估算 token 数，用于提示符里的占比（真实值以调用后返回为准）。"""
        try:
            import routehub

            return len(routehub.encode(model=model, text=text))
        except Exception:
            return int(len(text) / 1.4)

    while True:
        memory = MEMORY.read_text(encoding="utf-8")
        pct = (estimate(memory) + TEMPLATE_TOKENS) / MAX_CONTEXT * 100
        try:
            text = input(f"我[{pct:.3f}%]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        if text.lower() in EXITS:
            break

        # 全量记忆当 system，不做任何截断
        try:
            msg = llm.run(
                messages=[
                    {"role": "system", "content": memory},
                    {"role": "user", "content": text},
                ]
            )["choices"][0]["message"]
        except Exception as exc:
            name = type(exc).__name__
            print(f"\n调用失败：{name}: {exc}", file=sys.stderr)
            if "context" in name.lower() or "context" in str(exc).lower():
                print(f"上下文已超窗：memory.md 现有 {len(memory)} 字符。", file=sys.stderr)
            print("本次不写入记忆。", file=sys.stderr)
            break

        answer = str(msg.get("content") or "")

        print(f"deepseek: {answer}")

        stamp = datetime.now().strftime("%m-%d %H:%M")
        with MEMORY.open("a", encoding="utf-8") as f:
            f.write(f"- [{stamp}] 用户：{text}\n")
            f.write(f"- [{stamp}] 助手：{answer}\n")


if __name__ == "__main__":
    main()
