"""案例1：只有提示词（PureAgent = LLM + Prompt）。

不保留任何跨调用的提示词（无 system、无历史），每次调用都把"用户原始输入"
原样作为唯一 command 发给 LLM（= 文档里 command = input），
所以这次结果只能是对 llmdata 中已有能力的采样：prompt -> llmdata。

无记忆，故上下文占比恒为 0。采样记录与脚本解耦：只有显式给出记录文件地址
（--log，或交互里 /log）才落盘，不输入则不记录；记录只用于对比，从不回灌模型。

    python Agent.py                                # 交互，不记录
    python Agent.py --log samples/samples.md        # 交互，记录到指定文件
    python Agent.py "写一首关于秋天的七言绝句"          # 单次采样，不记录
    python Agent.py -l samples/samples.md "提示词"    # 单次采样并记录
"""

import os
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent

MODEL = "deepseek-flash"
TEMPERATURE = 0.0
MAX_TOKENS = 10000  # 推理型模型先吃“思考 token”，给够，否则正文为空；可用 SA_MAX_TOKENS 覆盖
EXITS = {"exit", "quit", ":q"}


def parse_args(argv: list[str]) -> tuple[Path | None, str]:
    """拆出记录文件地址（--log/-l/--log=路径）与提示词，其余按顺序拼成 prompt。"""
    log: Path | None = None
    rest: list[str] = []
    args = list(argv)
    while args:
        arg = args.pop(0)
        path = None
        if arg in ("--log", "-l"):
            path = args.pop(0).strip() if args else ""
        elif arg.startswith("--log="):
            path = arg[len("--log=") :].strip()
        if path is None:
            rest.append(arg)
            continue
        if not path:
            raise SystemExit("记录文件地址不能为空，例如：--log samples/samples.md")
        log = Path(path).expanduser()
    return log, " ".join(rest).strip()


def write_record(log: Path, prompt: str, answer: str, tokens: int) -> None:
    """把一次采样追加到外部记录文件（只做对比用，不回灌模型）。"""
    log.parent.mkdir(parents=True, exist_ok=True)
    new = not log.is_file() or log.stat().st_size == 0
    stamp = datetime.now().strftime("%m-%d %H:%M")
    with log.open("a", encoding="utf-8") as f:
        if new:
            f.write(f"# {log.name} 采样记录（只做对比，不回灌模型）\n\n")
        f.write(f"- [{stamp}] prompt（{tokens} tok）\n")
        f.write(f"  - 用户：{prompt}\n")
        f.write(f"  - 助手：{answer}\n")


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
    temperature = float(os.getenv("SA_TEMPERATURE") or TEMPERATURE)
    max_tokens = int(os.getenv("SA_MAX_TOKENS") or MAX_TOKENS)
    llm = LiteLLM(
        model_name=model,
        temperature=temperature,
        max_tokens=max_tokens,
        return_all=True,
    )

    def estimate(text: str) -> int:
        """本地估算 token 数，仅用于提示符显示。"""
        try:
            import routehub

            return len(routehub.encode(model=model, text=text))
        except Exception:
            return int(len(text) / 1.4)

    def show(choice: dict, resp: dict) -> None:
        """按「思考过程 / 最终正文」两段展示，段头带该段 token 用量。"""
        msg = choice.get("message") or {}
        usage = resp.get("usage") or {}
        detail = usage.get("completion_tokens_details") or {}
        think = str(msg.get("reasoning_content") or "").strip()
        body = str(msg.get("content") or "").strip()
        total = usage.get("completion_tokens")
        r_tok = detail.get("reasoning_tokens")
        if r_tok is None:
            r_tok = estimate(think) if think else 0
        c_tok = max(0, total - r_tok) if isinstance(total, int) else estimate(body)

        print(f"\n── 思考过程 · {r_tok} tok ──")
        print(think or "（无）")
        print(f"\n── 最终正文 · {c_tok} tok ──")
        print(body or "（空）")

    def trace(resp: dict, choice: dict) -> None:
        """实验用：一行预算元数据（SA_TRACE=1 时输出）。"""
        usage = resp.get("usage") or {}
        detail = usage.get("completion_tokens_details") or {}
        print(
            f"[账本] prompt={usage.get('prompt_tokens')} completion={usage.get('completion_tokens')}"
            f" reasoning={detail.get('reasoning_tokens', '?')} finish={choice.get('finish_reason')}"
            f" max_tokens={max_tokens}",
            file=sys.stderr,
        )

    def sample(text: str, log: Path | None) -> str | None:
        """一次调用 = 一条 prompt，不带任何其它提示词；log 为 None 时不落盘。"""
        try:
            resp = llm.run(messages=[{"role": "user", "content": text}])
        except Exception as exc:
            name = type(exc).__name__
            print(f"\n调用失败：{name}: {exc}", file=sys.stderr)
            print("不记录本次采样。", file=sys.stderr)
            return None

        choice = resp["choices"][0]
        answer = str((choice.get("message") or {}).get("content") or "")
        show(choice, resp)
        if os.getenv("SA_TRACE"):
            trace(resp, choice)

        if not answer.strip():
            print(
                f"不记录本次采样（正文为空，finish={choice.get('finish_reason')}，"
                f"预算 max_tokens={max_tokens} 不足）。",
                file=sys.stderr,
            )
            return None

        if log is not None:
            try:
                write_record(log, text, answer, estimate(text))
            except OSError as exc:
                print(f"记录写入失败：{exc}", file=sys.stderr)
        return answer

    log, preset = parse_args(sys.argv[1:])

    # 命令行直传：把提示词当作"已知唯一变量"做一次对比采样
    if preset:
        where = f"记录→{log}" if log else "不记录"
        print(f"[model] {model}   max_tokens={max_tokens}   temp={temperature}   （单次采样，{where}）")
        sys.exit(0 if sample(preset, log) is not None else 1)

    print(f"[model] {model}   max_tokens={max_tokens}   temp={temperature}   (回车发送，exit 退出；/log 文件地址 打开记录，/log 关闭记录)")
    while True:
        tag = f"记录:{log}" if log else "不记录"
        try:
            text = input(f"我[无记忆|{tag}]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        if text.lower() in EXITS:
            break
        if text == "/log" or text.startswith("/log "):
            arg = text[len("/log") :].strip()
            log = Path(arg).expanduser() if arg else None
            print(f"[记录] {log}" if log else "[记录] 关闭，本次起不再落盘")
            continue
        sample(text, log)


if __name__ == "__main__":
    main()
