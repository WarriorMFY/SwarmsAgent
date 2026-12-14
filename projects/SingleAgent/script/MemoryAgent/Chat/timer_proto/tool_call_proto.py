"""DeepSeek function calling(tool) 验证脚本 —— 给智能体挂"定时提醒"工具。

【教学版】四步闭环的每一次"收/发报文"都会摊开打印，帮你吃透机制：
  ① 声明工具：请求体带 tools:[...] + tool_choice:auto
  ② 判调没调：看 finish_reason 和 message.tool_calls（空=普通聊天，非空=要调工具）
  ③ 回填历史：把带 tool_calls 的 assistant 原样放回 history → 执行 → append role=tool 结果（带 tool_call_id）
  ④ 二轮拿回复：把工具结果喂回去再调一次，这次 content 才是自然语言

定时器只承载"何时唤醒 + 是否重复"，不含提醒内容（内容在对话上下文里）。

运行：
    python tool_call_proto.py            # 跑内置多轮 demo（重点看第 3->4 轮靠上下文接上）
    python tool_call_proto.py --say "5分钟后提醒我拿外卖"
    python tool_call_proto.py --compact  # 少打印原始 JSON，只看流程骨架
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

COMPACT = "--compact" in sys.argv          # 关掉大段 JSON dump
CALL_SEQ = 0                                # 全局：第几次真正打 API，便于对照

# ---- 工具定义：只负责"到点唤醒"，不携带内容 ----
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


# ---------------- 打印小工具 ----------------

def hr(ch="─", n=78):
    print(ch * n)


def step(no, title):
    print(f"\n  \033[96m【第{no}步·{title}】\033[0m" if not COMPACT else f"\n  【第{no}步·{title}】")


def dump(label, obj, limit=600):
    """ pretty-print 一段报文；COMPACT 或超长时截断。"""
    if COMPACT:
        return
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if len(text) > limit:
        text = text[:limit] + f"\n  …（截断，共 {len(text)} 字，去 --compact 可看更全）"
    print(f"    {label}:")
    for ln in text.splitlines():
        print(f"      {ln}")


def history_roles(messages):
    """ 把当前 history 压成一行角色链，直观看它怎么增长。"""
    out = []
    for m in messages:
        r = m["role"]
        if r == "assistant" and m.get("tool_calls"):
            out.append("assistant(tool_calls)")
        elif r == "tool":
            out.append(f"tool←{m.get('name','?')}")
        else:
            out.append(r)
    return " → ".join(out)


# ---------------- API ----------------

def load_key() -> str:
    for base in [HERE, *HERE.parents]:
        for f in (base / ".env", base / "doc" / ".env"):
            if f.is_file():
                for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line.startswith("DEEPSEEK_API_KEY") and "=" in line:
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("找不到 DEEPSEEK_API_KEY")


def call_api(key: str, messages: list, note: str) -> dict:
    global CALL_SEQ
    CALL_SEQ += 1
    body = {
        "model": MODEL, "messages": messages, "tools": TOOLS,
        "tool_choice": "auto", "temperature": 0,
    }
    print(f"\n    ✉ 发请求 #{CALL_SEQ}（{note}）  history {len(messages)} 条：{history_roles(messages)}")
    if not COMPACT:
        print(f"      ├ 请求体顶层键: {list(body.keys())}  ← ① tools/tool_choice 就在这里")
        dump("└ 本次实际发送的 messages", messages, limit=1400)
    req = urllib.request.Request(API_URL, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        choice = json.loads(resp.read().decode("utf-8"))["choices"][0]
    msg = choice["message"]
    fr = choice.get("finish_reason")
    has_tc = bool(msg.get("tool_calls"))
    print(f"    ⤴ 收响应 #{CALL_SEQ}  finish_reason={fr}  tool_calls={'有('+str(len(msg['tool_calls']))+'个)' if has_tc else '无'}  content={'空/null' if not msg.get('content') else '有正文'}")
    dump("└ 响应 choice.message", msg, limit=1000)
    return choice  # {message:{role,content,tool_calls?}, finish_reason}


def extract_jsonish(s: str) -> dict:
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", s, re.S)
        return json.loads(m.group(0)) if m else {}


# ---------------- 一轮对话：把四步闭环显式拆开 ----------------

def turn(key: str, messages: list, user_text: str, expect: str) -> None:
    hr("═")
    print(f"▶ 用户说：「{user_text}」")
    print(f"  预期：{expect}")
    hr("─")

    messages.append({"role": "user", "content": user_text})

    # ===== ②判调没调：先打一次 API，看模型要不要调工具 =====
    step("1+2", "声明工具并发第一枪 → 判模型是否调工具")
    ch = call_api(key, messages, note="首轮：看是否要调工具")
    msg = ch["message"]
    fr = ch.get("finish_reason")
    tcs = msg.get("tool_calls") or []

    # 情况 A：模型选择调工具
    if tcs:
        print(f"\n    ★ finish_reason={fr} 且 tool_calls 非空 → 模型决定【调用工具】")
        # ③回填历史：必须把带 tool_calls 的 assistant 原样放回历史（content 可为 null）
        step("3", "回填 assistant(带tool_calls) → 执行工具 → append role=tool 结果")
        asst = {"role": "assistant", "content": msg.get("content"), "tool_calls": tcs}
        messages.append(asst)
        dump("已放回历史的 assistant 消息", asst, limit=800)
        if msg.get("content"):
            print(f"    (首轮附带的正文) {msg['content']}")
        for tc in tcs:
            fn = tc["function"]["name"]
            raw_args = tc["function"]["arguments"]
            args = extract_jsonish(raw_args)
            print(f"    🔧 收到 tool_call: id={tc['id']}  name={fn}")
            print(f"       ├ arguments 原始串: {raw_args!r}   ← 注意它是「JSON 字符串」不是对象")
            print(f"       └ 解析成参数:       {json.dumps(args, ensure_ascii=False)}")
            # —— 模拟"程序据此建定时器"，然后回填工具结果 ——
            result = {"ok": True, "timerId": abs(hash(tc["id"])) % 1000, "note": "定时器已创建（纯唤醒，无内容）"}
            tool_msg = {"role": "tool", "tool_call_id": tc["id"], "name": fn,
                        "content": json.dumps(result, ensure_ascii=False)}
            messages.append(tool_msg)
            print(f"    ↩ 回填 role=tool：tool_call_id={tc['id']}（必须与上面 id 对齐）")
            dump("       工具结果消息", tool_msg, limit=500)

        # ④二轮：把工具结果喂回去，拿最终自然回复
        step("4", "带工具结果再打一次 → 这次才出自然语言回复")
        ch2 = call_api(key, messages, note="二轮：工具结果已在 history 里")
        reply = (ch2["message"].get("content") or "").strip()
        messages.append({"role": "assistant", "content": reply})
        print(f"\n    ✅ 最终回复（给用户看的）：{reply}")
    # 情况 B：没调工具（普通聊天 / 或该追问时间）
    else:
        print(f"\n    ○ finish_reason={fr} 且无 tool_calls → 模型决定【不调工具，直接回话】")
        reply = (msg.get("content") or "").strip()
        messages.append({"role": "assistant", "content": reply})
        print(f"    ✅ 最终回复（无工具）：{reply}")

    print(f"\n    ⛁ 本轮结束，history 现在 {len(messages)} 条：{history_roles(messages)}")


DEMO = [
    ("帮我记一下，明天记得带伞",       "普通对话，不该调工具 → 情况B"),
    ("5分钟后提醒我拿外卖",            "该调工具 onetime → 情况A，走完①②③④"),
    ("提醒我多喝水",                   "想提醒但没给时间 → 不该调工具，应追问几点（情况B）"),
    ("早上8点",                        "只补时间 → 靠上下文接上前一句「喝水」→ 该调工具（情况A）★关键"),
    ("每天早上7点提醒我称体重",         "该调工具 daily（情况A）"),
]


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    key = load_key()
    now = datetime.now()
    clock = f"{now:%Y-%m-%d %H:%M} {WEEKDAYS[now.weekday()]}"
    base = [
        {"role": "system", "content":
            f"你是聊天助手，当前时间 {clock}。用中文口语化回复，像微信聊天，可自然带 1~2 个表情，别复述确认。\n"
            "涉及'定时提醒'时用 create_timer 工具，且必须遵守工具描述里的铁律（没时间就先追问、不要自己编时间、不要调工具）。"
         },
    ]
    print(f"[model] {MODEL}  function calling 教学版  now={clock}  {'COMPACT精简模式' if COMPACT else '完整报文模式'}")
    if not COMPACT:
        print("提示：每一枪都会打印【发出去的 messages】和【收回的 choice.message】原文；盯 tool_calls / tool_call_id / finish_reason 三处即可看懂闭环。")
    hr("═")
    print("① 本次请求恒定携带的工具声明（TOOLS）：")
    dump("   tools[0].function", TOOLS[0]["function"], limit=1200)

    if "--say" in sys.argv:
        msgs = list(base)
        turn(key, msgs, sys.argv[sys.argv.index("--say") + 1], "单句模式（从零上下文开始）")
        return
    msgs = list(base)
    for i, (t, exp) in enumerate(DEMO, 1):
        print(f"\n########## DEMO 第 {i} 轮 ##########")
        turn(key, msgs, t, exp)
    hr("═")
    print("全部跑完。回看第 3→4 轮：'提醒我多喝水'(没建) 与 '早上8点'(靠 history 接上) —— pending 槽因此可删。")


if __name__ == "__main__":
    main()
