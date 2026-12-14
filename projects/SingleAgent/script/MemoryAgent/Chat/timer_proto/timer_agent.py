"""定时提醒管理·对话原型（封闭测试环境，不依赖安卓/不排真闹钟）。

设计理念（本版）：创建与关闭彻底解耦，两端都由用户意图驱动——
- 创建：**直接**按用户意图。管理通道只发「当前时间 + 抽取提示词 + 用户输入」（不发 memory.md），
  大模型只回 create/none；有意图就新建一个特定时间的定时器。删除不归模型管。
- 关闭：**间接**按用户意图，纯代码扳机，且**按创建时模型判定的类型**分两种：
  一次性(onetime)：到点触发 poke 报一次就结束（报完即移除）；
  重复(recurring)：到点触发 poke，发出->续命留着，首次返回【静默】-> 代码关掉它。
  静默是 poke 读 memory.md 得出的，而 memory 里“办完了/不用提醒了”正是用户意图的沉淀——所以关闭也间接由用户意图决定。

即"用户说建就建，模型说'没事了(静默)'就自动收"。触发后走现有提醒逻辑留到安卓侧，这里只做闭环验证。

运行：
    python timer_agent.py            # 交互 REPL
    python timer_agent.py --demo     # 跑内置生命周期用例
REPL 指令：直接输入=对助手说话(会写进模拟 memory 并尝试建定时)；`fire`=模拟到点触发一次；`list`=看状态；`exit`。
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
REARM = timedelta(minutes=60)          # 未静默时定时器的续命间隔（模拟整点节奏）
EXITS = {"exit", "quit", ":q"}
CMDS = {"fire", "list"}


# ---------- 基础设施 ----------

def load_key() -> str:
    for base in [HERE, *HERE.parents]:
        for f in (base / ".env", base / "doc" / ".env"):
            if f.is_file():
                for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line.startswith("DEEPSEEK_API_KEY") and "=" in line:
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("找不到 DEEPSEEK_API_KEY（检查 doc/.env）")


def call_llm(key: str, system: str, user: str, max_tokens: int = 256) -> str:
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
    return {"action": "none", "_parse_error": raw}


def parse_time(s: str):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(s.strip(), fmt)
        except (ValueError, AttributeError):
            continue
    return None


# ---------- 通道一：管理通道（只负责"创建"，不发 memory） ----------

def build_create_prompt(now: datetime) -> str:
    clock = f"{now:%Y-%m-%d %H:%M} {WEEKDAYS[now.weekday()]}"
    return f"""你是"定时提醒创建器"。当前时间是 {clock}。
用户可能用自然语言新增一个定时提醒。你只输出一个 JSON 对象，禁止任何解释、禁止 Markdown 代码块。
字段：
- "action": "create" | "none"
- "text": 提醒内容（简短动宾短语，如"搭衣服"）；none 时留空字符串
- "fireTime": 触发时间，格式 "YYYY-MM-DD HH:MM"；none 时留空字符串
- "type": "onetime" | "recurring"
规则：
- "X分钟/小时后提醒我Y""明天/周几/几点提醒我Y" 这类只响一次 -> create, type=onetime。
- "每天/每周X/以后每天都提醒我Y" 这类会反复 -> create, type=recurring，fireTime 填下一次。
- 其余一切（闲聊、提问、以及"取消/删除/改成…"）**一律 none**（删除由程序按别的规则处理，不归你判断）。
只输出 JSON。"""


def extract_create(key: str, now: datetime, text: str):
    raw = call_llm(key, build_create_prompt(now), text)
    spec = parse_json(raw)
    if str(spec.get("action", "")).lower() != "create":
        return None, spec
    return {"text": str(spec.get("text", "")).strip(),
            "fire": parse_time(str(spec.get("fireTime", ""))),
            "type": str(spec.get("type", "onetime")).strip() or "onetime"}, spec


# ---------- 通道二：poke 模拟（读 memory + 静默哨兵，与安卓同构） ----------

def build_poke_system(memory_text: str, now: datetime) -> str:
    # 新建的定时器 = 动态创建的老版时间槽：触发就走这份全局、无锚点的 poke 提示词。
    suffix = (f"请提醒用户当前时间 {now:%H:%M} 最应该做的事情。\n"
              f"如果这一刻没有需要提醒的事情，那么只输出一个标记：【静默】\n"
              f"注意：判定为无需提醒时，禁止输出任何其它文字、解释、称呼或标点，只回【静默】这四个字符。")
    return memory_text + "\n\n" + suffix


def is_silent(text: str) -> bool:
    return "【静默】" in text


# ---------- 定时器表 + 模拟记忆 ----------

class World:
    def __init__(self, key: str):
        self.key = key
        self.memory = []          # 模拟 memory.md 的对话流水
        self.timers = []          # {id, text, fire, repeat, closed}
        self._next = 1

    def memory_text(self) -> str:
        return "# 记忆\n\n## 对话流水\n\n" + "\n".join(self.memory)

    def say(self, text: str, now: datetime) -> list:
        """对话通道原样：写进 memory；再走管理通道看是否新建定时器。"""
        self.memory.append(f"- [{now:%m-%d %H:%M}] 用户：{text}")
        log = [f"  (写入 memory)"]
        timer, spec = extract_create(self.key, now, text)
        log.append(f"  管理通道 -> {json.dumps(spec, ensure_ascii=False)}")
        if timer:
            tid = self._next; self._next += 1
            self.timers.append({"id": tid, **timer, "closed": False})
            when = timer["fire"].strftime("%m-%d %H:%M") if timer["fire"] else "(时间未解析)"
            log.append(f"  已创建 #{tid} 「{timer['text']}」 @ {when} [{timer['type']}]")
        return log

    def fire(self, now: datetime) -> list:
        """模拟到点：对每条活跃定时器跑一次 poke。发->续命；首次静默->代码关闭。"""
        log = []
        for t in [x for x in self.timers if not x["closed"]]:
            reply = call_llm(self.key, build_poke_system(self.memory_text(), now),
                             "按【主动提醒】的规则，现在提醒我。", max_tokens=120).strip()
            silent = is_silent(reply)
            if t["type"] == "onetime":                       # 一次性：报完即结束
                t["closed"] = True
                if silent:
                    log.append(f"  #{t['id']}「{t['text']}」[一次性] poke=【静默】 -> 结束")
                else:
                    self.memory.append(f"- [{now:%m-%d %H:%M}] 助手：{reply}")
                    log.append(f"  #{t['id']}「{t['text']}」[一次性] 发出提醒：{reply}  (报完即结束)")
            else:                                            # 重复型：发->续命，首次静默->关闭
                if silent:
                    t["closed"] = True
                    log.append(f"  #{t['id']}「{t['text']}」[重复] poke=【静默】 -> 代码关闭该定时器")
                else:
                    self.memory.append(f"- [{now:%m-%d %H:%M}] 助手：{reply}")
                    t["fire"] = (t["fire"] or now) + REARM
                    log.append(f"  #{t['id']}「{t['text']}」[重复] 发出提醒：{reply}  (续命)")
        if not log:
            log.append("  （没有活跃定时器）")
        return log

    def dump(self) -> list:
        act = [t for t in self.timers if not t["closed"]]
        clo = [t for t in self.timers if t["closed"]]
        out = [f"  活跃定时器 {len(act)} 条："]
        out += [f"    #{t['id']} {t['text']} @ {t['fire']:%m-%d %H:%M} [{t['type']}]" for t in act] or ["    （无）"]
        out.append(f"  已关闭 {len(clo)} 条：" + ("、".join(f"#{t['id']}{t['text']}" for t in clo) or "（无）"))
        return out


# ---------- 运行入口 ----------

def repl(world: World):
    print(f"[model] {MODEL}   定时提醒原型(创建按意图/关闭按静默)   指令: fire / list / exit")
    while True:
        try:
            text = input("用户: ").strip()
        except (EOFError, KeyboardInterrupt):
            print(); break
        if not text or text.lower() in EXITS:
            break
        now = datetime.now()
        if text.lower() == "fire":
            print("\n".join(world.fire(now)))
        elif text.lower() == "list":
            print("\n".join(world.dump()))
        else:
            print("\n".join(world.say(text, now)))
        print()


DEMO = [
    # 一次性：到点报一次就结束
    ("say",  "5分钟后提醒我去搭衣服"),
    ("fire", None),
    ("list", None),
    # 重复型：先续命留着，用户说不用了之后靠静默关闭
    ("say",  "每天晚上10点提醒我吃维生素"),
    ("fire", None),
    ("say",  "维生素我以后不用你提醒了"),
    ("fire", None),
    ("list", None),
]


def demo(world: World):
    print(f"[model] {MODEL}   DEMO：创建(按意图) -> 触发(发->续命) -> 用户了结 -> 触发(静默->关闭)\n")
    base = datetime.now()
    for i, (kind, text) in enumerate(DEMO):
        now = base + timedelta(minutes=i)   # 每步推进一分钟，模拟时间流动
        head = {"say": f"用户说: {text}", "fire": ">> 到点触发 poke", "list": "== 状态 =="}[kind]
        print(head)
        out = {"say": lambda: world.say(text, now),
               "fire": lambda: world.fire(now),
               "list": lambda: world.dump()}[kind]()
        print("\n".join(out))
        print("-" * 60)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    world = World(load_key())
    if "--demo" in sys.argv:
        demo(world)
    else:
        repl(world)


if __name__ == "__main__":
    main()
