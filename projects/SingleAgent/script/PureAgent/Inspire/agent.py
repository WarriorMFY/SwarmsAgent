"""Inside：PureAgent「灵感启发」子场景原型 = 前端纲要工作台 + 后端一次采样。

与 deepseek-flash/agent.py 同一条原则：无 system、无历史、服务端不落盘。每轮发给
LLM 的 command 都由前端携带的完整纲要现场拼出，状态（【已确认】/【待确认】）只存活
在那段提示词里——所以它仍是 PureAgent，不是 MemoryAgent。

    python agent.py                 # http://127.0.0.1:8799
    python agent.py --port 9000     # 换端口
    python agent.py --effort none   # 默认关思考（实测 deepseek-flash 只有 none 真生效）

界面两个动作共用同一套无状态单发：`POST /api/inspire` 续写新条目，`POST /api/complete`
是用户输入区的右键「补全」——只把光标所处的第 N 行正文补完，其余行仅作上下文。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent

MODEL = "deepseek-flash"
MAX_TOKENS = 8000
DEFAULT_COUNT = 3
DEFAULT_EFFORT = ""  # 空 = 不传该参数，走服务端默认（thinking + high）
# 实测：思考模式下 temperature 传了不报错也不生效，故这里不再暴露给用户
EFFORTS = ("", "low", "high", "max", "none")
DIRECTIONS = ("横向", "纵向", "反向")

INDEX_RE = re.compile(r"^\s*(\d+(?:\.\d+)*)\s*[.、]?\s*\S", re.M)
ITEM_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?P<no>\d+(?:\.\d+)*)\s*[.、]?\s*"
    r"[【\[]?(?P<dir>横向|纵向|反向)[】\]]?\s*[】\]]?\s*[:：]?\s*(?P<body>.+)$"
)
MARK_RE = re.compile(r"[【\[]\s*(?:已确认|待确认)\s*[】\]]")
PREFIX_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?\d+(?:\.\d+)*\s*[.、]?\s*"
    r"(?:[【\[]?(?:横向|纵向|反向)[】\]]?\s*[】\]]?\s*[:：]?\s*)?"
)

_llm_cache: dict[str, object] = {}


def load_env() -> None:
    from dotenv import load_dotenv

    for base in HERE.parents:
        for f in (base / ".env", base / "doc" / ".env"):
            if f.is_file():
                load_dotenv(f)
                return


def get_llm(effort: str):
    """按 effort 取（并缓存）一个 LiteLLM 实例，构造方式与 agent.py 一致。"""
    if effort not in _llm_cache:
        from swarms.utils.litellm_wrapper import LiteLLM

        kwargs = {}
        if effort:
            kwargs["reasoning_effort"] = effort
        _llm_cache[effort] = LiteLLM(
            model_name=MODEL,
            max_tokens=MAX_TOKENS,
            return_all=True,
            **kwargs,
        )
    return _llm_cache[effort]


def last_index(outline: str) -> str:
    """取纲要里最后一个编号，用于告诉模型从哪里续写。"""
    nums = INDEX_RE.findall(outline)
    return nums[-1] if nums else "1"


def next_index(outline: str) -> str:
    """把最后一个编号的末位 +1，例如 1.3 -> 1.4、2 -> 3。"""
    last = last_index(outline)
    head, _, tail = last.rpartition(".")
    return f"{head}.{int(tail) + 1}" if head else str(int(tail) + 1)


def build_complete_prompt(outline: str, line_no: int, focus: str | None = None) -> tuple[str, str]:
    """右键「补全」用：只针对第 line_no 行（0 基）要正文，其余行仅作上下文。

    focus 不为 None 时表示只补行内那一段（例如双引号内部），而不是整行。
    """
    lines = outline.splitlines()
    line = lines[line_no] if 0 <= line_no < len(lines) else ""
    target = line if focus is None else focus
    scope = "" if focus is None else "中引号括住的那一段（引号外面的字不要动）"
    prompt = f"""你在补全一份正在生长的纲要，方括号是条目的状态标记。整份纲要如下，补全结果不要与其它条目重复。

【纲要·用户输入区】
{outline.strip() or "（空）"}

现在请只补全第 {line_no + 1} 行{scope}：
{target or "（空）"}

输出规则（违反任一条即作废）：
1. 只输出要补的文字；编号、方向、【已确认】这类标记以及外层的引号都不是正文，不要再写
2. 要补的文字若已有内容，只输出它后面还要接的那部分，不要重复原有文字
3. 要补的文字若还是空的，就直接写出它应有的内容，不要以连接标点开头
4. 不超过 40 字，一句话，不解释、不举例
5. 只输出一行，不要标题、前言、总结"""
    return prompt, target


def clean_body(text: str) -> str:
    """把模型返回的第一行正文洗干净：去掉编号/方向/状态标记与多余符号。"""
    for raw in text.splitlines():
        line = re.sub(r"^\s*[-*\u2022]+\s*", "", raw.replace("**", "")).strip()
        if not line:
            continue
        line = PREFIX_RE.sub("", line)
        line = MARK_RE.sub("", line).strip().strip("【】[]").strip()
        line = re.sub(r"^[:：]\s*", "：", line)  # 开头连接标点统一成全角冒号，不留半角尾空格
        if line:
            return line
    return ""


def build_prompt(outline: str, count: int, dirs: list[str], effort: str) -> str:
    """把「用户输入区」拼成这一轮唯一的 command。"""
    picked = [d for d in DIRECTIONS if d in dirs] or ["横向"]
    desc = {"横向": "新增并列条目", "纵向": "细化已有条目", "反向": "对已确认条目的反例或替代"}
    mix = "、".join(f"{d}（{desc[d]}）" for d in picked)
    think = (
        "直接作答，不必展开推理。" if effort == "none" else "先在内部核对已有条目，确保新启发不与它们重复。"
    )
    return f"""你在续写一份正在生长的纲要，方括号是条目的状态标记。

【纲要·用户输入区】
{outline.strip() or "（空，请先给出顶层条目）"}

{think}
请给出恰好 {count} 条新启发，方向限定在：{mix}。

输出规则（违反任一条即作废）：
1. 每条一行，行首不要任何符号，格式严格为：编号 [方向] 正文
2. 编号从 {next_index(outline)} 起连续递增，不得与上面已有编号重复
3. 方向只能是 {" / ".join(picked)} 之一
4. 正文不超过 40 字，不解释、不举例、不写标点以外的修饰
5. 不要标题、前言、总结、结束语，只输出这 {count} 行"""


def parse_items(text: str, fallback_dir: str = "横向") -> list[dict]:
    """把模型正文切成启发条目；编号/方向缺失时兜底，保证前端拿到的结构稳定。"""
    items: list[dict] = []
    for raw in text.splitlines():
        # 先剥掉模型偶尔加上的列表符号与加号，契约以外的排版不该让一条启发白白丢掉
        line = re.sub(r"^\s*[-*\u2022+]+\s*", "", raw.replace("**", "")).strip().strip("*").strip()
        if not line or ("】" in line and "纲要" in line):
            continue
        m = ITEM_RE.match(line)
        if m:
            body = m.group("body").rstrip("【】").strip()
            items.append({"no": m.group("no"), "dir": m.group("dir"), "body": body})
        elif re.match(r"^\d+(\.\d+)*", line):
            no = line.split()[0]
            items.append({"no": no, "dir": fallback_dir, "body": re.sub(r"^\d+(\.\d+)*\s*[.、]?\s*", "", line)})
    return items


def complete(outline: str, line_no: int, effort: str, focus: str | None = None) -> dict:
    """右键「补全」：把光标那一行的正文补完，同样一次采样、服务端不存状态。"""
    prompt, target = build_complete_prompt(outline, line_no, focus)
    llm = get_llm(effort)
    prev = dict(getattr(llm, "usage", None) or {})
    started = time.time()
    resp = llm.run(messages=[{"role": "user", "content": prompt}])
    answer, reasoning, usage = extract_answer(resp)
    if "note" in usage:
        usage = usage_since(llm, prev)
    return {
        "prompt": prompt,
        "target": target,
        "answer": answer,
        "body": clean_body(answer),
        "reasoning": reasoning,
        "usage": usage,
        "elapsed": round(time.time() - started, 2),
    }


def extract_answer(resp) -> tuple[str, str, dict]:
    """三种返回形态都要接住：dict（开思考）、str（关思考）、以及 swarms 兜底。"""
    if isinstance(resp, str):
        return resp, "", {"note": "关思考：返回体是纯字符串，无 usage"}
    usage = resp.get("usage") or {}
    detail = usage.get("completion_tokens_details") or {}
    choice = (resp.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    return (
        str(msg.get("content") or ""),
        str(msg.get("reasoning_content") or ""),
        {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": detail.get("reasoning_tokens"),
            "finish": choice.get("finish_reason"),
        },
    )


def usage_since(llm, prev: dict) -> dict:
    """关思考时只回字符串，就从包装器上的累计 usage 取差值当本轮账。"""
    u = getattr(llm, "usage", None) or {}
    delta = lambda k: (u.get(k) or 0) - (prev.get(k) or 0)
    return {
        "prompt_tokens": delta("input_tokens"),
        "completion_tokens": delta("output_tokens"),
        "reasoning_tokens": delta("reasoning_tokens"),
        "finish": "stop",
    }


def inspire(outline: str, count: int, dirs: list[str], effort: str) -> dict:
    prompt = build_prompt(outline, count, dirs, effort)
    llm = get_llm(effort)
    prev = dict(getattr(llm, "usage", None) or {})  # 包装器上的 usage 是累计值，算差才是本轮
    started = time.time()
    resp = llm.run(messages=[{"role": "user", "content": prompt}])
    answer, reasoning, usage = extract_answer(resp)
    if "note" in usage:
        usage = usage_since(llm, prev)
    return {
        "prompt": prompt,
        "answer": answer,
        "reasoning": reasoning,
        "items": parse_items(answer),
        "usage": usage,
        "elapsed": round(time.time() - started, 2),
        "next": next_index(outline),
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/", "/index.html"):
            page = HERE / "index.html"
            self._send(200, page.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/meta":
            self._json(200, {"model": MODEL, "max_tokens": MAX_TOKENS, "efforts": EFFORTS, "default_effort": DEFAULT_EFFORT, "directions": list(DIRECTIONS)})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path not in ("/api/inspire", "/api/complete"):
            self._json(404, {"error": "not found"})
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or b"{}"))
            effort = str(body.get("effort", DEFAULT_EFFORT))
            if self.path == "/api/inspire":
                result = inspire(
                    str(body.get("outline", "")),
                    max(1, min(8, int(body.get("count") or DEFAULT_COUNT))),
                    list(body.get("dirs") or ["横向"]),
                    effort,
                )
            else:
                line_no = int(body.get("line") or 0)
                headings = str(body.get("outline", "")).splitlines()
                if not (0 <= line_no < len(headings)):
                    raise ValueError(f"行号越界：{line_no}")
                result = complete(str(body.get("outline", "")), line_no, effort, None if body.get("focus") is None else str(body.get("focus")))
            self._json(200, result)
        except Exception as exc:  # 前端要能看到失败原因，而不是转圈
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[inside] %s\n" % (fmt % args))


def main() -> None:
    global DEFAULT_EFFORT

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_env()

    ap = argparse.ArgumentParser(description="PureAgent / Inside 灵感启发原型")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--effort", default=DEFAULT_EFFORT, choices=EFFORTS, help="默认思考档；none=关思考")
    args = ap.parse_args()
    DEFAULT_EFFORT = args.effort

    print(f"[inside] http://{args.host}:{args.port}/   model={MODEL}   effort={DEFAULT_EFFORT or 'default'}")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
