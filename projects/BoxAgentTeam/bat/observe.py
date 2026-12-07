"""可观测性：链路事件流 + 计数器 + 队列心跳。

BAT 的链路是「消息 → 客服 → 工单 → 研发 → 播报」五个跳点，
出问题时最想知道的只有三件事：**卡在哪一跳、卡了多久、谁干的**。
所以这里只提供三样东西：

1. `event()`：一个跳点发生就写一条 JSON 行到 data/trace.jsonl（可轮转），
   同时在内存留最近 300 条给 /api/diag 现查，不用去翻日志；
2. `count()` / `timer`：计数器与耗时统计，回答「今天开了几张单、失败几次」；
3. `queue()`：后台队列的每次 tick 心跳，回答「调度还活着吗、上一轮多慢」。

事件与业务日志的分工：业务日志给人看（logger），事件给机器看（jsonl + diag）。
两者都写，但不要互相替代——日志会刷屏，事件不会。
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

from bat import config

_lock = threading.RLock()
_recent: deque = deque(maxlen=300)
_counters: Dict[str, int] = {}
_timers: Dict[str, Dict[str, float]] = {}
# 每段只留最近 200 个样本：均值会被一次卡顿带偏，p95 才能回答「大多数客户等了多久」
_samples: Dict[str, deque] = {}
_SAMPLE_MAX = 200
_queues: Dict[str, Dict[str, Any]] = {}
_started = time.time()
_write_failures = 0


def new_trace() -> str:
    """一轮处理的追踪号：同一条消息的所有跳点共用它，便于串起来看。"""
    return uuid.uuid4().hex[:8]


def _now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def _rotate_if_needed() -> None:
    """trace.jsonl 超过上限就轮转一份，只留最近两代。"""
    path = config.TRACE_FILE
    try:
        if path.stat().st_size < config.TRACE_MAX_BYTES:
            return
    except OSError:
        return
    old = path.with_name(path.stem + ".1" + path.suffix)
    try:
        if old.exists():
            old.unlink()
        path.replace(old)
    except OSError:
        pass


def event(name: str, **fields: Any) -> Dict[str, Any]:
    """记一个跳点。字段随场景自带：cid / ticket / msg / ok / ms / err。

    写盘失败不能影响业务：只累加一个计数器，等 /api/diag 自己暴露出来。
    第一个参数叫 name 不叫 kind，是因为调用方常会传 kind="delivered" 这种字段。
    """
    global _write_failures
    record: Dict[str, Any] = {"ts": _now(), "kind": name}
    # 业务字段里也可能叫 kind（例如播报类型）：不允许它盖掉事件名
    record.update({k: v for k, v in fields.items() if k != "kind" and v is not None})
    with _lock:
        _recent.append(record)
    line = json.dumps(record, ensure_ascii=False)
    try:
        config.ensure_dirs()
        _rotate_if_needed()
        with open(config.TRACE_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        with _lock:
            _write_failures += 1
    return record


def count(name: str, n: int = 1) -> int:
    """计数器 +n，返回累计值。"""
    with _lock:
        _counters[name] = _counters.get(name, 0) + n
        return _counters[name]


def timer(name: str, ms: float) -> None:
    """记一次耗时样本（毫秒）。留 count/sum/max/last 与新近 200 个样本算分位。"""
    with _lock:
        row = _timers.setdefault(name, {"count": 0.0, "sum_ms": 0.0, "max_ms": 0.0, "last_ms": 0.0})
        row["count"] += 1
        row["sum_ms"] += ms
        row["max_ms"] = max(row["max_ms"], ms)
        row["last_ms"] = ms
        _samples.setdefault(name, deque(maxlen=_SAMPLE_MAX)).append(ms)


def _percentile(values: List[float], pct: float) -> float:
    """最近邻分位数：样本少时也能给出一个保守值，不靠插值假装平滑。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(pct / 100.0 * (len(ordered) - 1)))))
    return round(ordered[idx], 1)


@contextmanager
def span(name: str, **fields: Any) -> Iterator[Dict[str, Any]]:
    """计时一个跳点，成功失败都落一条事件（失败带 err）。

        with span("cs.reply", msg=3, cid=cid) as sp:
            ...
            sp["ok"] = True
    """
    began = time.time()
    detail: Dict[str, Any] = {"ok": False}
    try:
        yield detail
    except Exception as exc:
        detail["ok"] = False
        detail["err"] = f"{type(exc).__name__}: {exc}"[:300]
        raise
    finally:
        ms = round((time.time() - began) * 1000, 1)
        event(name, ms=ms, **{**fields, **detail})
        timer(name, ms)


def queue(name: str, ok: bool, ms: float, error: str = "") -> None:
    """后台队列的心跳：每 tick 一次，看得见「活着但一直在报错」这种状态。"""
    with _lock:
        row = _queues.setdefault(
            name,
            {"ticks": 0, "errors": 0, "consecutive_errors": 0, "last_ms": 0.0, "last_ok": True, "last_ts": ""},
        )
        row["ticks"] += 1
        row["last_ms"] = ms
        row["last_ok"] = ok
        row["last_ts"] = _now()
        if ok:
            row["consecutive_errors"] = 0
        else:
            row["errors"] += 1
            row["consecutive_errors"] += 1
            row["last_error"] = error[:300]
        if not ok:
            count("queue.errors")


def uptime() -> float:
    return round(time.time() - _started, 1)


def snapshot(recent: int = 40, cid: str = "") -> Dict[str, Any]:
    """给 /api/diag 用的快照：一眼看完服务健康与最近链路。"""
    with _lock:
        rows: List[Dict[str, Any]] = list(_recent)
        counters = dict(_counters)
        timers = {
            name: {
                "count": int(val["count"]),
                "avg_ms": round(val["sum_ms"] / val["count"], 1) if val["count"] else 0.0,
                "max_ms": round(val["max_ms"], 1),
                "last_ms": val["last_ms"],
                "p50_ms": _percentile(list(_samples.get(name, [])), 50),
                "p95_ms": _percentile(list(_samples.get(name, [])), 95),
            }
            for name, val in _timers.items()
        }
        queues = json.loads(json.dumps(_queues))
        write_failures = _write_failures
    if cid:
        rows = [r for r in rows if str(r.get("cid") or "") == cid]
    return {
        "uptime_s": uptime(),
        "pid": os.getpid(),
        "counters": counters,
        "timers": timers,
        "queues": queues,
        "trace_write_failures": write_failures,
        "recent": rows[-recent:],
    }
