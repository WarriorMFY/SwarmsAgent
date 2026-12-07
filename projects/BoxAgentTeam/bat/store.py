"""消息存储：JSONL 追加写 + 内存索引。

单进程、单事件循环使用：读走内存副本，写用线程锁保护后追加落盘。
不做数据库——骨架阶段重启后能接着聊，比能查历史更重要。
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from bat import config

_lock = threading.Lock()
_messages: List[Dict[str, Any]] = []
_loaded = False
# 客服调用失败次数与上次失败时间：同一条客户消息不无限重试，也不能 0.5s 撞一次
_failures: Dict[int, int] = {}
_failure_ts: Dict[int, float] = {}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load() -> None:
    global _loaded
    if _loaded:
        return
    with _lock:
        if _loaded:
            return
        config.ensure_dirs()
        raw = config.MESSAGES_FILE.read_text(encoding="utf-8")
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                _messages.append(json.loads(line))
            except json.JSONDecodeError:
                # 半行或手改坏了：宁丢一条，也不能让服务起不来
                continue
        _loaded = True


def all_messages(client: Optional[str] = None) -> List[Dict[str, Any]]:
    """全量消息的浅拷贝，调用方随便改。

    传 client 就只返回这个客户自己的帖子：归属靠消息上的 client 字段，
    不靠昵称（两个客户可以都叫「客户」）。
    """
    _load()
    with _lock:
        rows = [dict(m) for m in _messages]
    if client is None:
        return rows
    return [m for m in rows if str(m.get("client") or "") == client]


def since(last_id: int) -> List[Dict[str, Any]]:
    """网页轮询用：只取 id 大于 last_id 的新消息。"""
    return [m for m in all_messages() if int(m.get("id", 0)) > last_id]


def append(role: str, author: str, content: str, **extra: Any) -> Dict[str, Any]:
    """追加一条消息。

    role: user（客户）/ cs（客服）/ system（系统通告）
    extra: 常见为 reply_to=<客户消息 id>（这条回复对应哪条提问）、
           client=<客户身份>（归属）、ticket=<工单号>
    """
    _load()
    with _lock:
        msg: Dict[str, Any] = {
            "id": (int(_messages[-1]["id"]) + 1) if _messages else 1,
            "ts": _now(),
            "role": role,
            "author": author,
            "content": content,
        }
        msg.update(extra)
        _messages.append(msg)
        line = json.dumps(msg, ensure_ascii=False)
        # 落盘也在锁里：否则两个线程可能把两行交错写进文件，
        # 重启后读回来的 id 顺序就和内存不一致了
        try:
            with open(config.MESSAGES_FILE, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            # 写不进去就当没这条：宁可丢一条，也不能内存有、磁盘无
            _messages.pop()
            raise
    return dict(msg)


def pending_user_messages() -> List[Dict[str, Any]]:
    """还没被任何回复认领的客户消息（按时间先后）。

    hidden 的客户消息（探针、开关测试）不进队列：它们只是验证 HTTP 层，
    不应该去烧模型、也不应该在客户帖子里留下痕迹。
    """
    messages = all_messages()
    handled = {
        int(m["reply_to"])
        for m in messages
        if m.get("reply_to") is not None
    }
    return [
        m
        for m in messages
        if m.get("role") == "user"
        and not m.get("hidden")
        and int(m["id"]) not in handled
    ]


def note_failure(message_id: int) -> int:
    """记一次失败，返回累计次数。"""
    with _lock:
        _failures[message_id] = _failures.get(message_id, 0) + 1
        _failure_ts[message_id] = time.time()
        return _failures[message_id]


def retry_wait(message_id: int) -> float:
    """还差多少秒才能重试这条消息；0 表示现在就能试。

    没有退避时，模型持续报错会让队列每 0.5s 撞一次同一条消息，
    既烧钱又把日志刷成一片——退避按失败次数翻倍。
    """
    with _lock:
        count = _failures.get(message_id, 0)
        last = _failure_ts.get(message_id, 0.0)
    if not count:
        return 0.0
    delay = config.CS_RETRY_BACKOFF * (2 ** max(0, count - 1))
    return max(0.0, last + delay - time.time())


def fail_count(message_id: int) -> int:
    with _lock:
        return _failures.get(message_id, 0)


def clear_failure(message_id: int) -> None:
    """这条消息已经处理完了：清掉失败计数，别让它泄露到下一轮。"""
    with _lock:
        _failures.pop(message_id, None)
        _failure_ts.pop(message_id, None)


def deliverable_names(owner: Optional[str] = None) -> List[str]:
    """交付包列表（data/deliverables 下按名称排序的文件）。

    给了 owner 就只返回他有份的：
    - 他名下工单交付的文件；
    - 没被任何工单引用的文件（手工上传/公共素材）。
    这样别人的交付包不会出现在自己的侧栏，但上传区不会变成黑洞。
    """
    config.ensure_dirs()
    names = sorted(p.name for p in config.DELIVERABLES_DIR.iterdir() if p.is_file())
    if owner is None:
        return names
    owned: set = set()
    claimed: set = set()
    for row in _tickets():
        delivery = str(row.get("delivery") or "")
        if not delivery:
            continue
        claimed.add(delivery)
        if str(row.get("owner") or "") == owner:
            owned.add(delivery)
    return [n for n in names if n in owned or n not in claimed]


# ── 工单：客服 Agent 登记需求的真实副作用 ───────────────────
def _tickets() -> List[Dict[str, Any]]:
    config.ensure_dirs()
    if not config.TICKETS_FILE.exists():
        return []
    out: List[Dict[str, Any]] = []
    for line in config.TICKETS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def create_ticket(
    audience: str,
    need: str,
    delivery_form: str = "",
    owner: str = "",
    owner_name: str = "",
) -> str:
    """落一张工单到 data/tickets.jsonl，返回工单号 BAT-YYYYMMDD-NN。

    owner 是客户身份（浏览器本地生成的 cid），不是昵称：昵称可以重名，
    工单归属必须能跟消息对得上人。
    """
    with _lock:
        tickets = _tickets()
        today = datetime.now().strftime("%Y%m%d")
        prefix = f"BAT-{today}-"
        seq = sum(1 for t in tickets if str(t.get("id", "")).startswith(prefix)) + 1
        ticket = {
            "id": f"{prefix}{seq:02d}",
            "ts": _now(),
            "updated": _now(),
            # 归属：客户身份 + 当时用的昵称
            "owner": owner,
            "owner_name": owner_name,
            "audience": audience,
            "need": need,
            "delivery_form": delivery_form,
            # accepted → in_progress → delivered / blocked
            "status": "accepted",
            # 研发给客服看的内部备注，不进消息流，客户看不到
            "comment": "",
            # 对外交付件（产品包压缩包）：客户下载到的就是它
            "delivery": "",
            # 产品包目录名：内部定位用，前端拿它拼在线试用的地址
            "package": "",
            # 返工次数：超限就标 blocked，不能无限烧钱
            "attempts": 0,
            # 客户对 blocked 工单的补充，由客服写回，研发下一次开工读它
            "feedback": [],
            # 交付完成后是否已由客服向客户播报
            "announced": False,
        }
        config.ensure_dirs()
        with open(config.TICKETS_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ticket, ensure_ascii=False) + "\n")
    return str(ticket["id"])


def tickets(
    status: Optional[str] = None, owner: Optional[str] = None
) -> List[Dict[str, Any]]:
    """工单列表（可按状态、按归属过滤）。"""
    out = _tickets()
    if status is not None:
        out = [t for t in out if t.get("status") == status]
    if owner is not None:
        out = [t for t in out if str(t.get("owner") or "") == owner]
    return out


def _write_tickets(rows: List[Dict[str, Any]]) -> None:
    """整体重写工单表：工单带状态与内部备注，不适合纯追加。"""
    config.ensure_dirs()
    tmp = config.TICKETS_FILE.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    tmp.replace(config.TICKETS_FILE)


def update_ticket(ticket_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    """改一张工单的字段，返回更新后的副本；工单不存在返回 None。"""
    with _lock:
        rows = _tickets()
        for row in rows:
            if str(row.get("id")) == ticket_id:
                row.update(fields)
                row["updated"] = _now()
                _write_tickets(rows)
                return dict(row)
    return None


def claim_ticket(ticket_id: str) -> bool:
    """原子认领：只有 accepted 才能被抢到 in_progress，防止重复开工。"""
    with _lock:
        rows = _tickets()
        for row in rows:
            if str(row.get("id")) == ticket_id:
                if row.get("status") != "accepted":
                    return False
                row["status"] = "in_progress"
                row["updated"] = _now()
                _write_tickets(rows)
                return True
    return False


def ticket_stats(owner: Optional[str] = None) -> Dict[str, int]:
    """网页侧展示用的工单分布；给了 owner 就只算这个客户的。"""
    stats = {"accepted": 0, "in_progress": 0, "delivered": 0, "blocked": 0}
    for row in _tickets():
        if owner is not None and str(row.get("owner") or "") != owner:
            continue
        key = str(row.get("status") or "accepted")
        stats[key] = stats.get(key, 0) + 1
    return stats


def add_feedback(ticket_id: str, owner: str, answer: str) -> Optional[Dict[str, Any]]:
    """把客户对 blocked 工单的补充写回工单，并重新排回 accepted 等开工。

    这是总纲里「卡单能被客户回答解开」的唯一通道：
    - 只能改自己名下的工单（归属校验）；
    - 只有 blocked 能补，其他状态说明研发没在等这个答复；
    - 补完 attempts 归零，否则一次返工就会触发上限。
    """
    with _lock:
        rows = _tickets()
        for row in rows:
            if str(row.get("id")) != ticket_id:
                continue
            if str(row.get("owner") or "") != owner:
                return None
            if row.get("status") != "blocked":
                return None
            feedback = list(row.get("feedback") or [])
            feedback.append(answer)
            row.update(
                status="accepted",
                feedback=feedback,
                attempts=0,
                announced=False,
                # 旧卡点已由客户回答解决，清掉免得下次开工误读
                comment="",
                updated=_now(),
            )
            _write_tickets(rows)
            return dict(row)
    return None


def ticket_count() -> int:
    return len(_tickets())


def recover_in_progress(max_age: Optional[float] = None, reason: str = "") -> List[str]:
    """把停在 in_progress 的工单退回 accepted。

    claim 一旦把状态写成 in_progress，研发进程如果被强杀（断电、Ctrl-C、模型挂死），
    这张单就再也没人捡——因为调度只扫 accepted。这是链路上最容易漏的死角，
    所以启动时全量回收（max_age=None），运行中定期只收超龄的。
    """
    limit = 0.0 if max_age is None else max_age  # None = 全部回收（启动时用）
    now = datetime.now()
    recovered: List[str] = []
    with _lock:
        rows = _tickets()
        for row in rows:
            if row.get("status") != "in_progress":
                continue
            age = limit
            try:
                age = (now - datetime.fromisoformat(str(row.get("updated") or row.get("ts")))).total_seconds()
            except (TypeError, ValueError):
                pass  # 时间戳解析不了：当成超龄，总比永远挂着好
            if age < limit:
                continue
            row["status"] = "accepted"
            row["comment"] = reason or f"上一轮构建中断（{int(age)}s 无更新），已自动重新排队"
            row["updated"] = _now()
            recovered.append(str(row.get("id")))
        if recovered:
            _write_tickets(rows)
    return recovered


def resolve_deliverable(name: str) -> Optional[Any]:
    """按文件名取交付包路径；越界或不存在返回 None。"""
    config.ensure_dirs()
    root = config.DELIVERABLES_DIR.resolve()
    path = (root / name).resolve()
    if path.parent != root or not path.is_file():
        return None
    return path
