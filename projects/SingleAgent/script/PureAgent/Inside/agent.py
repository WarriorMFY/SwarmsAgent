"""Inside：PureAgent「灵感启发」子场景原型 = 前端纲要工作台 + 后端一次采样。

与 deepseek-flash/agent.py 同一条原则：无 system、无历史、服务端不落盘。每轮发给
LLM 的 command 都由前端携带的完整纲要现场拼出，状态（【已确认】/【待确认】）只存活
在那段提示词里——所以它仍是 PureAgent，不是 MemoryAgent。

    python agent.py                 # http://127.0.0.1:8799
    python agent.py --port 9000     # 换端口
    python agent.py --effort none   # 默认关思考（实测 deepseek-flash 只有 none 真生效）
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


def inspire(outline: str, count: int, dirs: list[str], effort: str) -> dict:
    prompt = build_prompt(outline, count, dirs, effort)
    llm = get_llm(effort)
    prev = dict(getattr(llm, "usage", None) or {})  # 包装器上的 usage 是累计值，算差才是本轮
    started = time.time()
    resp = llm.run(messages=[{"role": "user", "content": prompt}])
    answer, reasoning, usage = extract_answer(resp)
    if "note" in usage:  # 关思考时只回字符串，从包装器上的累计 usage 兜底取账
        u = getattr(llm, "usage", None) or {}
        delta = lambda k: (u.get(k) or 0) - (prev.get(k) or 0)
        usage = {
            "prompt_tokens": delta("input_tokens"),
            "completion_tokens": delta("output_tokens"),
            "reasoning_tokens": delta("reasoning_tokens"),
            "finish": "stop",
        }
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
        if self.path != "/api/inspire":
            self._json(404, {"error": "not found"})
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or b"{}"))
            result = inspire(
                str(body.get("outline", "")),
                max(1, min(8, int(body.get("count") or DEFAULT_COUNT))),
                list(body.get("dirs") or ["横向"]),
                str(body.get("effort", DEFAULT_EFFORT)),
            )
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
