"""工具注册 + 交互式验证 REPL —— 你敲消息，看模型会不会调 create_timer。

只做一件事：把 create_timer 工具挂上，你发一句，它打印：
  · 能不能调用（有没有 tool_calls）
  · 调用的话，解析出来的参数 fireTime / repeat
  · 模型给用户看的最终正文

支持多轮上下文（能验"早上8点"接住上一句"提醒我喝水"）。
定时器只承载"何时唤醒 + 是否重复"，不含内容。

运行：
    python tool_repl.py
交互指令：
    reset  -> 清空上下文   exit/quit/q -> 退出
"""

import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
API_URL = "https://api.deepseek.com/v1/chat/completions"
MODEL = "deepseek-chat"
TIMEOUT = 40
WEEKDAYS = "周一 周二 周三 周四 周五 周六 周日".split()

# ---- 注册的工具：只负责"到点唤醒"，不携带内容 ----
TOOLS = [{
    "type": "function",
    "function": {
        "name": "create_timer",
        "description": (
            "当且仅当用户想在未来的某个时刻收到提醒时调用。只设定唤醒时刻和是否重复，"
            "提醒内容由对话上下文承载，本工具不接收文本内容。"
            "铁律：必须在用户已明确给出【时间】时才调用；若用户只说要做某事却没给时间，"
            "不要调用本工具，改用自然语言追问『几点提醒』。取消/修改/闲聊也不要调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "fireTime": {"type": "string", "description": "唤醒时间，格式 YYYY-MM-DD HH:MM，相对时间须按当前时间换算"},
                "repeat": {"type": "string", "enum": ["onetime", "daily", "weekly"], "description": "onetime=只响一次；daily=每天；weekly=每周"},
            },
            "required": ["fireTime", "repeat"],
        },
    },
}]


def load_key() -> str:
    for base in [HERE, *HERE.parents]:
        for f in (base / ".env", base / "doc" / ".env"):
            if f.is_file():
                for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line.startswith("DEEPSEEK_API_KEY") and "=" in line:
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("找不到 DEEPSEEK_API_KEY")


def call_api(key: str, messages: list) -> dict:
    body = {"model": MODEL, "messages": messages, "tools": TOOLS,
            "tool_choice": "auto", "temperature": 0}
    req = urllib.request.Request(API_URL, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))["choices"][0]


def extract_jsonish(s: str) -> dict:
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", s, re.S)
        return json.loads(m.group(0)) if m else {}


def turn(key: str, messages: list, user_text: str) -> None:
    messages.append({"role": "user", "content": user_text})
    ch = call_api(key, messages)
    msg = ch["message"]
    tcs = msg.get("tool_calls") or []

    if not tcs:                                   # ❌ 没调用工具
        reply = (msg.get("content") or "").strip()
        messages.append({"role": "assistant", "content": reply})
        print(f"  可调用? 否  (finish_reason={ch.get('finish_reason')})")
        print(f"  正文    : {reply}")
        return

    # ✅ 调用工具
    messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": tcs})
    for tc in tcs:
        args = extract_jsonish(tc["function"]["arguments"])
        print(f"  可调用? 是  -> {tc['function']['name']}")
        print(f"  参数      : fireTime={args.get('fireTime')}  repeat={args.get('repeat')}")
        result = {"ok": True, "timerId": abs(hash(tc["id"])) % 1000, "note": "定时器已创建（纯唤醒，无内容）"}
        messages.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["function"]["name"],
                         "content": json.dumps(result, ensure_ascii=False)})
    ch2 = call_api(key, messages)                 # 二轮拿正文
    reply = (ch2["message"].get("content") or "").strip()
    messages.append({"role": "assistant", "content": reply})
    print(f"  正文      : {reply}")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    key = load_key()
    now = datetime.now()
    clock = f"{now:%Y-%m-%d %H:%M} {WEEKDAYS[now.weekday()]}"
    base = [{"role": "system", "content":
        f"你是聊天助手，当前时间 {clock}。用中文口语化回复，像微信聊天，可自然带 1~2 个表情，别复述确认。\n"
        "涉及'定时提醒'时用 create_timer 工具，且必须遵守工具描述里的铁律（没时间就先追问、不要自己编时间、不要调工具）。"}]
    msgs = list(base)
    print(f"[{MODEL}] 已注册工具 create_timer  当前时间 {clock}")
    print("输入消息回车验证；reset 清上下文；exit 退出\n")
    while True:
        try:
            text = input("你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye"); break
        if not text:
            continue
        if text.lower() in ("exit", "quit", "q"):
            print("bye"); break
        if text.lower() == "reset":
            msgs = list(base); print("  (上下文已清空)\n"); continue
        try:
            turn(key, msgs, text)
        except Exception as e:
            print(f"  ! 出错: {e}")
        print()


if __name__ == "__main__":
    main()
