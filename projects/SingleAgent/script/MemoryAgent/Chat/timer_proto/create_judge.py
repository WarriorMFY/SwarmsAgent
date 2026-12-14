"""单独测试链：用户输入 → LLM(只发场景提示词) → 判断是否建定时器 → 输出规格。

特殊行为：建定时意图明确但没给时间 → 不静默也不瞎编，而是产出一条需拼接到本轮回复的追句（真实 app 中与会话通道的回复拼在一起发）。

只验这一条链，不碰 poke、不碰定时器生命周期。
与"整点链已删、单引擎"设计配套：创建通道 system = **只发定时管理场景提示词，不带 memory.md**，
模型只回 create / none（删除、修改都不归它，靠 poke 静默间接生效）。

用法：
    python create_judge.py            # 跑内置探针用例（--batch 默认）
    python create_judge.py --say "5分钟后提醒我拿外卖"
    python create_judge.py --repl   # 进交互模式
"""

import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
API_URL = "https://api.deepseek.com/v1/chat/completions"
MODEL = "deepseek-chat"
TEMPERATURE = 0.0
TIMEOUT = 30
WEEKDAYS = "周一 周二 周三 周四 周五 周六 周日".split()


def load_key() -> str:
    for base in [HERE, *HERE.parents]:
        for f in (base / ".env", base / "doc" / ".env"):
            if f.is_file():
                for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line.startswith("DEEPSEEK_API_KEY") and "=" in line:
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("找不到 DEEPSEEK_API_KEY（检查 doc/.env）")


def call_llm(key: str, system: str, user: str, max_tokens: int = 200) -> str:
    body = json.dumps({
        "model": MODEL, "temperature": TEMPERATURE, "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }).encode("utf-8")
    req = urllib.request.Request(API_URL, data=body, method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]


def parse_json(raw: str) -> dict:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    return {"action": "PARSE_FAIL", "_raw": raw}


def parse_time(s: str):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(s.strip(), fmt)
        except (ValueError, AttributeError):
            continue
    return None


def load_memory(path: str) -> str:
    p = Path(path)
    if not p.is_absolute():
        p = HERE / path
    if not p.is_file():
        raise SystemExit(f"memory 文件不存在：{p}")
    return p.read_text(encoding="utf-8", errors="ignore").strip()


def build_system(now: datetime) -> str:
    clock = f"{now:%Y-%m-%d %H:%M} {WEEKDAYS[now.weekday()]}"
    return f"""【定时提醒管理指令】
定时器只负责"到点唤醒"，不携带任何提醒内容（内容躺在 memory.md 里、到点由提醒逻辑自己读）。所以你只判断：**用户这句要不要在未来某时刻唤醒一次、这个时刻是几点、是只一次还是重复**。
当前时间是 {clock}。只输出一个 JSON 对象，禁止任何解释、禁止 Markdown 代码块。
字段：
- "action": "create" | "none"
- "reason": 一句话说明判定依据（不超过 20 字）
- "fireTime": 唤醒时间 "YYYY-MM-DD HH:MM"；none 或时间未给时留空
- "type": "onetime" | "recurring"
- "interval": 仅 recurring 填 "daily" 或 "weekly"，否则留空
规则：
- "X分钟/小时后提醒我""明天/周几/几点提醒我" 只响一次 -> create, type=onetime, fireTime 按当前时间换算。
- "每天/每周X/以后每天都…" 会反复 -> create, type=recurring, interval=daily/weekly，fireTime 填下一次。
- 明确要新增提醒但**没给任何时间** -> create, fireTime 留空（程序会追问时间，你不用编）。
- 取消/删除/修改/停用、或陈述已完成/闲聊/提问 -> 一律 none。
只输出 JSON。"""


NEED_TIME_MSG = "请告诉我具体时间，否则我不知道何时给你发消息提醒！"


def judge(key: str, now: datetime, text: str) -> dict:
    raw = call_llm(key, build_system(now), text)
    spec = parse_json(raw)
    spec["needTime"] = False
    spec["appendReply"] = ""
    if str(spec.get("action", "")).lower() == "create":
        ft = str(spec.get("fireTime", "")).strip()
        t = parse_time(ft)
        if t:
            spec["_parsed_time"] = t.strftime("%m-%d %H:%M")
        elif not ft:
            # 建定时意图明确但没给时间 -> 本轮回复需追加“请告诉我具体时间…”
            spec["_parsed_time"] = "<缺时间>"
            spec["needTime"] = True
            spec["appendReply"] = NEED_TIME_MSG
        else:
            spec["_parsed_time"] = "<时间解析失败>"
    return spec


# ---- 探针用例：覆盖 create / none / 记忆交互 / 无时间 / 删除 / 陈述 ----
CASES = [
    "5分钟后提醒我拿外卖",
    "每天早上7点提醒我称体重",
    "以后每周日晚上提醒我整理下周计划",
    "明天下午三点开会，提前提醒我准备PPT",
    "提醒我多喝水",
    "记得提醒我给绿萝浇水",
    "取消绿萝浇水的提醒",
    "我刚才把快递拿回来了",
    "今天天气真不错啊",
    "把喝水改成每小时提醒一次",
]


def run_batch(key: str):
    now = datetime.now()
    print(f"[model] {MODEL}  (只发场景提示词，不带 memory)  now={now:%Y-%m-%d %H:%M}\n")
    for i, text in enumerate(CASES, 1):
        spec = judge(key, now, text)
        act = str(spec.get("action", "?")).lower()
        mark = "建定时" if act == "create" else "不建" if act == "none" else "!! " + act
        extra = ""
        if act == "create":
            extra = f" | 唤醒@ {spec.get('_parsed_time','')} [{spec.get('type','')}{('/' + spec.get('interval','')) if spec.get('interval') else ''}]"
        print(f"{i:>2}. 「{text}」\n    -> {mark}{extra}   依据: {spec.get('reason','')}")
        if spec.get("needTime"):
            print(f"       ↳ 本轮最终回复 = 对话回复 + 「{spec['appendReply']}」")


# ---------- 带"待补时间"挂起槽的多轮闭环 ----------

class Store:
    def __init__(self):
        self.timers = []          # {id,text,fire,type,interval}
        self.pending = None       # {"text","type","interval"} 等时间补全
        self._next = 1

    def create(self, fire, typ, interval):
        tid = self._next; self._next += 1
        self.timers.append({"id": tid, "fire": fire, "type": typ, "interval": interval})
        self.pending = None
        return self.timers[-1]

    def dump(self):
        act = [f"#{t['id']}@{t['fire']:%m-%d %H:%M}[{t['type']}]" for t in self.timers]
        return "定时器(纯唤醒,无内容): " + ("、".join(act) or "无") + f"  | 待补时间的排程: {self.pending['type'] if self.pending else '无'}"


def ask_time(key, now, text):
    """pending 时专用：只从这句里补出'唤醒时间'；不带 memory、不含内容。返回 ('time',dt)/('cancel',None)/('none',None)。"""
    clock = f"{now:%Y-%m-%d %H:%M} {WEEKDAYS[now.weekday()]}"
    sysp = (f"当前时间 {clock}。用户先前想设一个定时提醒但没说时间，你已请其补时间。\n"
            f"现在只判断用户这一句：\n"
            f"- 给出了时间 -> 输出 {{\"result\":\"time\",\"fireTime\":\"YYYY-MM-DD HH:MM\"}}（相对时间按当前时间换算）\n"
            f"- 表示算了/不用/取消 -> 输出 {{\"result\":\"cancel\"}}\n"
            f"- 仍与时间无关 -> 输出 {{\"result\":\"none\"}}\n"
            f"只输出 JSON，禁止解释。")
    spec = parse_json(call_llm(key, sysp, text, max_tokens=80))
    r = str(spec.get("result", "")).lower()
    if r == "time":
        t = parse_time(str(spec.get("fireTime", "")))
        return ("time", t) if t else ("none", None)
    if r == "cancel":
        return ("cancel", None)
    return ("none", None)


def process(store, key, now, text):
    """一轮：返回 (结果说明, 需拼接到对话回复后的追句)。"""
    spec = judge(key, now, text)
    act = str(spec.get("action", "")).lower()
    if act == "create" and spec.get("needTime"):
        store.pending = {"type": spec.get("type", "onetime"), "interval": spec.get("interval", "")}
        return "create缺时间 -> 挂起一个待定时唤醒排程", NEED_TIME_MSG
    if act == "create" and spec.get("_parsed_time"):
        t = parse_time(str(spec.get("fireTime", "")))
        tm = store.create(t, spec.get("type", "onetime"), spec.get("interval", ""))
        return f"建唤醒 #{tm['id']} @{tm['fire']:%m-%d %H:%M}[{tm['type']}]（不含内容）", ""
    # 通用判为 none：若此刻有挂起，试补时间
    if store.pending:
        kind, t = ask_time(key, now, text)
        if kind == "time":
            p = store.pending
            tm = store.create(t, p["type"], p["interval"])
            return f"补时间成功 -> 建唤醒 #{tm['id']} @{tm['fire']:%m-%d %H:%M}[{tm['type']}]", ""
        if kind == "cancel":
            store.pending = None
            return "用户取消 -> 丢弃待定时排程", ""
        return "仍无时间 -> 继续等待", NEED_TIME_MSG
    return "非建定时意图 -> 忽略", ""


FLOW = [
    "提醒我喝水",
    "早上8点",
    "明天下午3点提醒我交物业费",
    "记得提醒我给花浇水",
    "今天天气不错",
    "算了不用了",
]


def run_flow(key):
    base = datetime.now()
    store = Store()
    print(f"[model] {MODEL}  多轮闭环(待补时间) 起始={base:%Y-%m-%d %H:%M}\n")
    for i, text in enumerate(FLOW):
        stamp = base + timedelta(minutes=i)
        desc, append = process(store, key, stamp, text)
        print(f"{i+1}. 用户:「{text}」  (本轮 {stamp:%H:%M})")
        print(f"    -> {desc}")
        if append:
            print(f"    ↳ 对话回复 + 「{append}」")
        print(f"    状态: {store.dump()}\n")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    key = load_key()
    args = sys.argv[1:]
    if "--flow" in args:
        run_flow(key)
    elif "--say" in args:
        text = args[args.index("--say") + 1]
        print(json.dumps(judge(key, datetime.now(), text), ensure_ascii=False, indent=2))
    elif "--repl" in args:
        print(f"[model] {MODEL}  交互模式(不带 memory)   输入 exit 退出")
        while True:
            try:
                t = input("用户: ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not t or t.lower() in {"exit", "quit"}:
                break
            print(json.dumps(judge(key, datetime.now(), t), ensure_ascii=False))
    else:
        run_batch(key)


if __name__ == "__main__":
    main()
