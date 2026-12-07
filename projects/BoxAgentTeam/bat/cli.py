"""BAT 自检命令行：把「链路到底通不通」变成一条命令。

    python -m bat.cli health                 # 环境快照 + 工单分布
    python -m bat.cli diag  [--cid C]        # 队列心跳、计数、最近事件
    python -m bat.cli trace [--cid C] [-n 30]# 事件流逐行看（含耗时）
    python -m bat.cli probe                  # 异常输入矩阵：14 条断言
    python -m bat.cli sim "需求原文" --cid X --author 小王
                                             # 模拟一次客户发言，等客服真的回
    python -m bat.cli watch --cid X -t 90    # 盯一段时间窗口里的消息流

设计原则：只用标准库（urllib），对着**正在运行的服务**说话；
不 import bat.web，免得把服务端状态带进探针进程。
返回码：0 全通过，1 有断言失败（probe）或超时（sim/watch）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_BASE = "http://127.0.0.1:8787"


def _request(
    base: str, path: str, method: str = "GET", data: Optional[bytes] = None, ctype: str = "application/json"
) -> Tuple[int, bytes]:
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _json(base: str, path: str, **kw: Any) -> Tuple[int, Any]:
    status, raw = _request(base, path, **kw)
    try:
        return status, json.loads(raw.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return status, {"raw": raw[:200].decode("utf-8", "replace")}


def _post(base: str, content: str, cid: str, author: str, probe: bool = False) -> Tuple[int, Any]:
    payload: Dict[str, Any] = {"content": content, "cid": cid, "author": author}
    if probe:
        # 探针消息只测 HTTP 层：不进后台队列、不进客户帖子
        payload["probe"] = True
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return _json(base, "/api/messages", method="POST", data=body)


def _msgs(base: str, cid: str, since: int = 0) -> List[Dict[str, Any]]:
    """取增量消息；状态接口是只读的，偶发抖动就重试两下。"""
    for _ in range(3):
        status, body = _json(base, f"/api/state?since={since}&cid={cid}")
        if status == 200:
            return list(body.get("messages") or [])
        time.sleep(0.5)
    return []


# ── probe：异常输入矩阵 ─────────────────────────────────────────────
def probe(base: str) -> int:
    cid = f"probe-{int(time.time())}"
    checks: List[Tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))

    def code_of(path: str, method: str = "GET", data: Optional[bytes] = None) -> int:
        return _request(base, path, method=method, data=data)[0]

    # 1~3 消息入口的输入校验
    status, _ = _json(base, "/api/messages", method="POST", data=b'{"content":"   ","cid":"x"}')
    check("空内容 → 400", status == 400, f"实际 {status}")
    status, _ = _json(base, "/api/messages", method="POST", data=b"{not json")
    check("非法 JSON → 400", status == 400, f"实际 {status}")
    big = json.dumps({"content": "字" * 5000, "cid": cid}, ensure_ascii=False).encode("utf-8")
    status, _ = _json(base, "/api/messages", method="POST", data=big)
    check("超长消息 → 413", status == 413, f"实际 {status}")

    # 4 归属：没有 cid 的消息不该进库（否则归属信息永久丢失）
    status, _ = _json(base, "/api/messages", method="POST", data=b'{"content":"no cid"}')
    check("缺 cid → 400", status == 400, f"实际 {status}")

    # 5~7 读取路径的边界
    status, _ = _json(base, "/api/state?since=-1")
    check("since=-1 不炸（200）", status == 200, f"实际 {status}")
    status, body = _json(base, "/api/state?since=999999")
    check(
        "since=999999 返回空",
        status == 200 and body.get("messages") == [],
        str(body.get("messages"))[:40],
    )
    check("下载穿越 → 404", code_of("/deliverables/../messages.jsonl") == 404)
    check("试用穿越 → 404", code_of("/packages/../../data/messages.jsonl") == 404)
    check("不存在的产品包 → 404", code_of("/packages/__nope__/") == 404)

    # 8~9 上传边界
    status = code_of("/api/deliverables", method="POST", data=b"")
    check("上传缺 file → 400", status == 400, f"实际 {status}")

    # 10~12 观测面
    status, health = _json(base, "/api/health")
    check("health 200", status == 200, f"实际 {status}")
    check("health 带 uptime/version", isinstance(health, dict) and "uptime_s" in health and "version" in health)
    status, diag = _json(base, "/api/diag")
    check("/api/diag 可用", status == 200 and "queues" in (diag or {}), f"实际 {status}")
    breaker = (health or {}).get("breaker") if isinstance(health, dict) else None
    check(
        "health 带熔断状态",
        isinstance(breaker, dict) and "open" in breaker,
        f"实际 {breaker}",
    )
    timers = (diag or {}).get("timers")
    check(
        "diag 带耗时分布",
        isinstance(timers, dict) and isinstance((diag or {}).get("breaker"), dict),
        f"实际 {type(timers).__name__}",
    )

    # 13 并发写入：同一客户 5 条同时发，id 必须唯一且都落库
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda i: _post(base, f"并发探针 {i}", cid, "探针", probe=True), range(5)))
    ids = [r[1].get("message", {}).get("id") for r in results if r[0] == 201]
    check("并发 5 条全部 201", len(ids) == 5, f"实际 {len(ids)}")
    check("并发 id 无重复", len(set(ids)) == len(ids), str(sorted(ids)))

    # 14 未知路由
    check("未知路由 → 404", code_of("/api/nope") == 404)

    width = max(len(name) for name, _, _ in checks)
    passed = 0
    for name, ok, detail in checks:
        mark = "PASS" if ok else "FAIL"
        passed += 1 if ok else 0
        print(f"  [{mark}] {name:<{width}}  {detail if not ok else ''}".rstrip())
    print(f"\n  {passed}/{len(checks)} 通过")
    print(f"  （探针消息标了 probe=true：不进队列、不进客户帖子，cid={cid}）")
    return 0 if passed == len(checks) else 1


# ── sim / watch：模拟客户走一圈闭环 ─────────────────────────────────
def sim(base: str, text: str, cid: str, author: str, timeout: float) -> int:
    status, body = _post(base, text, cid, author)
    if status != 201:
        print(f"  发送失败 {status}: {body}")
        return 1
    message_id = int(body["message"]["id"])
    print(f"  → #{message_id} {author}: {text}")
    began = time.time()
    while time.time() - began < timeout:
        # 只认比这条更新的消息：reply_to 不在对外字段里，时序上等价
        newer = [m for m in _msgs(base, cid, message_id - 1) if int(m.get("id", 0)) > message_id]
        if newer:
            for msg in newer:
                _print_message(msg)
            print(f"  ← 客服在 {time.time() - began:.1f}s 内回应")
            return 0
        time.sleep(1)
    print(f"  ✗ {timeout:.0f}s 内没有回复（看 /api/diag 的队列心跳与最近事件）")
    return 1


def _print_message(msg: Dict[str, Any]) -> None:
    tag = {"user": "客户", "cs": "客服", "system": "系统"}.get(str(msg.get("role")), str(msg.get("role")))
    extra = []
    if msg.get("ticket"):
        extra.append(f"ticket={msg['ticket']}")
    if msg.get("file"):
        extra.append(f"file={msg['file']}")
    if msg.get("package"):
        extra.append(f"pkg={msg['package']}")
    tail = ("  " + " ".join(extra)) if extra else ""
    print(f"  [{int(msg.get('id', 0)):>3}] {tag:<4} {str(msg.get('content', ''))[:60]}{tail}")


def watch(base: str, cid: str, seconds: float, since: int) -> int:
    began = time.time()
    seen = set()
    while time.time() - began < seconds:
        status, state = _json(base, f"/api/state?since={since}&cid={cid}")
        for msg in state.get("messages") or []:
            key = int(msg.get("id", 0))
            if key in seen:
                continue
            seen.add(key)
            _print_message(msg)
            since = max(since, key)
        time.sleep(1)
    print(f"  （{seconds:.0f}s 窗口结束，共 {len(seen)} 条新消息；工单分布见 health）")
    return 0


# ── 入口 ────────────────────────────────────────────────────────────
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="bat.cli", description="BoxAgentTeam 自检工具")
    parser.add_argument("--base", default=DEFAULT_BASE, help="服务地址，默认 127.0.0.1:8787")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="环境快照 + 工单分布")
    diag_p = sub.add_parser("diag", help="队列心跳、计数、最近事件")
    diag_p.add_argument("--cid", default="")
    diag_p.add_argument("-n", "--num", type=int, default=15)
    trace_p = sub.add_parser("trace", help="只看事件流")
    trace_p.add_argument("--cid", default="")
    trace_p.add_argument("-n", "--num", type=int, default=30)
    sub.add_parser("probe", help="异常输入矩阵自检")

    sim_p = sub.add_parser("sim", help="模拟客户发一句话并等回复")
    sim_p.add_argument("text")
    sim_p.add_argument("--cid", default="cli-client")
    sim_p.add_argument("--author", default="客户")
    sim_p.add_argument("-t", "--timeout", type=float, default=120)

    watch_p = sub.add_parser("watch", help="盯消息流")
    watch_p.add_argument("--cid", default="cli-client")
    watch_p.add_argument("-t", "--seconds", type=float, default=60)
    watch_p.add_argument("--since", type=int, default=0)

    args = parser.parse_args(argv)

    if args.cmd == "health":
        status, body = _json(args.base, "/api/health")
        print(json.dumps(body, ensure_ascii=False, indent=2))
        return 0 if status == 200 else 1

    if args.cmd == "diag":
        cid = f"&cid={args.cid}" if args.cid else ""
        status, body = _json(args.base, f"/api/diag?n={args.num}{cid}")
        if status != 200:
            print(f"  /api/diag 不可用（{status}）：{body}")
            return 1
        print(json.dumps({k: v for k, v in body.items() if k != "recent"}, ensure_ascii=False, indent=2))
        print("\n  最近事件：")
        for row in body.get("recent") or []:
            _print_event(row)
        return 0

    if args.cmd == "trace":
        cid = f"&cid={args.cid}" if args.cid else ""
        status, body = _json(args.base, f"/api/diag?n={args.num}{cid}")
        if status != 200:
            print(f"  /api/diag 不可用（{status}）")
            return 1
        for row in body.get("recent") or []:
            _print_event(row)
        return 0

    if args.cmd == "probe":
        print(f"  探针目标：{args.base}\n")
        return probe(args.base)

    if args.cmd == "sim":
        return sim(args.base, args.text, args.cid, args.author, args.timeout)

    if args.cmd == "watch":
        return watch(args.base, args.cid, args.seconds, args.since)

    parser.print_help()
    return 1


def _print_event(row: Dict[str, Any]) -> None:
    fields = " ".join(
        f"{k}={v}"
        for k, v in row.items()
        if k not in ("ts", "kind") and v not in ("", None)
    )
    print(f"  {str(row.get('ts', ''))[11:]} {str(row.get('kind', '')):<14} {fields}")


if __name__ == "__main__":
    sys.exit(main())
