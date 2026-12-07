"""网页端 = 总纲里的「公共通讯工具」，也是用户与研发团队之间唯一的隔离边界。

职责划分：
- HTTP 层：贴吧式页面、消息收发、交付包下载、在线试用、健康与诊断；
- 后台三段：接待（reply）、开工（build）、播报（announce），由 scheduler 统一跑。

每一段都自带三件事，出问题时不用猜：
1. 有超时（客服/研发各自上限），卡住不会拖死其他阶段；
2. 有事件（data/trace.jsonl + /api/diag），能查到「卡在哪一跳、多久」；
3. 有隔离（某一段抛异常只退避自己，不影响另外两段）。

客服与研发都是同步阻塞的 swarms Agent，所以统一丢线程池，别卡住事件循环。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Route

from bat import config, cs_agent, dev_agent, observe, scheduler, store
from bat.agent_io import AgentBusy

log = logging.getLogger("bat")


# ── 后台阶段 ①：接待客户消息 ─────────────────────────────────────────
async def _drain_pending() -> None:
    """把还没人认领的客户消息逐条交给常驻客服 Agent。"""
    for pending in store.pending_user_messages():
        message_id = int(pending["id"])
        # 归属跟着消息走：回复只能出现在提问者的帖子里
        client = str(pending.get("client") or "")

        # 失败过就先等退避，别拿 0.5s 的节奏连撞同一个错
        wait = store.retry_wait(message_id)
        if wait > 0:
            observe.count("cs.deferred")
            continue

        # 熔断开着：模型侧已经确认不可用（401 / 欠费 / 断网），
        # 再让每条消息白等「两次调用 + 退避」只会把队列堆成「发了不回」。
        # 直接给降级答复，冷却结束后自动半开试探。
        state = cs_agent.breaker_state()
        if state["open"] and not config.DRY_RUN:
            observe.count("cs.short_circuit")
            observe.event(
                "cs.short_circuit", msg=message_id, cid=client, remain_s=state["remain_s"]
            )
            store.append(
                "system", "系统", cs_agent.degraded_text(), reply_to=message_id, client=client
            )
            store.clear_failure(message_id)
            continue

        try:
            text = await asyncio.wait_for(
                asyncio.to_thread(cs_agent.handle, pending), timeout=config.CS_TIMEOUT
            )
        except AgentBusy:
            # 客服正在接待上一条：这一轮到此为止，下一轮再来
            observe.count("cs.deferred")
            return
        except asyncio.TimeoutError:
            attempts = store.note_failure(message_id)
            observe.count("cs.timeout")
            observe.event("cs.timeout", msg=message_id, cid=client, attempts=attempts)
            log.warning("客服超时（第 %s/%s 次）#%s", attempts, config.CS_RETRY, message_id)
            _give_up_reply(message_id, client, "超时")
            continue
        except Exception as exc:  # 模型抖动不能把常驻服务带崩
            attempts = store.note_failure(message_id)
            observe.count("cs.failed")
            observe.event(
                "cs.failed",
                msg=message_id,
                cid=client,
                attempts=attempts,
                err=f"{type(exc).__name__}: {exc}"[:200],
            )
            log.warning(
                "客服回复失败（第 %s/%s 次）#%s：%s: %s",
                attempts,
                config.CS_RETRY,
                message_id,
                type(exc).__name__,
                exc,
            )
            _give_up_reply(message_id, client, type(exc).__name__)
            continue

        store.clear_failure(message_id)
        if not text or cs_agent.is_skip(text):
            # Agent 自己判断这条不必回：认领掉，但不在消息流里显示
            store.append(
                "system", "系统", "", reply_to=message_id, hidden=True, client=client
            )
            observe.count("cs.skip")
            continue
        store.append("cs", config.CS_NAME, text, reply_to=message_id, client=client)
        observe.count("cs.replied")


def _give_up_reply(message_id: int, client: str, reason: str) -> None:
    """重试到上限：认领掉这条消息，给客户一句人话，不再无限烧钱。"""
    if store.fail_count(message_id) < config.CS_RETRY:
        return
    if store.fail_count(message_id) == config.CS_RETRY:
        store.append(
            "system", "系统", cs_agent.fallback(RuntimeError(reason)), reply_to=message_id, client=client
        )
        observe.count("cs.gave_up")
    store.clear_failure(message_id)


# ── 后台阶段 ②：开工做产品包 ─────────────────────────────────────────
# 研发返工次数记在工单的 attempts 上，不放内存：重启后不会白送一次重试。


def _find_ticket(ticket_id: str) -> Optional[Dict[str, Any]]:
    for row in store.tickets():
        if str(row.get("id")) == ticket_id:
            return row
    return None


def _fail_ticket(ticket_id: str, reason: str) -> None:
    """研发没交付或交付不完整：重试有限，超限标 blocked 交给客服。"""
    row = _find_ticket(ticket_id) or {}
    attempts = int(row.get("attempts") or 0) + 1
    observe.count("dev.failed")
    observe.event("dev.failed", ticket=ticket_id, attempts=attempts, reason=reason[:200])
    if attempts >= config.DEV_RETRY:
        store.update_ticket(
            ticket_id, status="blocked", comment=reason, attempts=attempts
        )
        log.warning("工单 %s 放弃（第 %s 次）：%s", ticket_id, attempts, reason)
    else:
        store.update_ticket(ticket_id, status="accepted", attempts=attempts)
        log.warning("工单 %s 回退重试（第 %s 次）：%s", ticket_id, attempts, reason)


def _verify_delivery(ticket_id: str, row: Dict[str, Any]) -> bool:
    """交付件必须真的能拿：zip 在、是合法 zip、产品包有入口。

    模型说「已交付」不算数——它可能只写了一个文件名，或者包目录被手工清了。
    """
    delivery = str(row.get("delivery") or "")
    zip_path = config.DELIVERABLES_DIR / delivery
    if not delivery or not zip_path.is_file():
        _fail_ticket(ticket_id, f"研发声称交付了 {delivery or '(空文件名)'}，但产物不存在")
        return False
    if not zipfile.is_zipfile(zip_path):
        _fail_ticket(ticket_id, f"交付件 {delivery} 不是有效的 zip")
        return False
    package = str(row.get("package") or "")
    if package and not (config.PACKAGES_DIR / package / "index.html").is_file():
        _fail_ticket(ticket_id, f"产品包 {package} 缺少入口 index.html")
        return False
    observe.count("dev.verified")
    return True


async def _build_tickets() -> None:
    """把 accepted 工单交给 2.2 研发。一次一张，串行，抢不到就算了。"""
    # 运行中兜底：研发线程被杀 / 卡死时，in_progress 会永远没人捡
    for ticket_id in store.recover_in_progress(config.ORPHAN_STALE):
        observe.count("ticket.recovered")
        observe.event("ticket.recovered", ticket=ticket_id, reason="stale in_progress")
        log.warning("工单 %s 长时间停在 in_progress，已重新排队", ticket_id)

    due = store.tickets(status="accepted")[:1]
    if not due:
        return
    ticket = due[0]
    ticket_id = str(ticket["id"])

    # 模型侧已经熔断（401/欠费/断网）：开工也只会白失败一次，还会把工单错记成
    # blocked，让客服去问客户「请确认」——那是假问题。这里原样退回队列，
    # 不消耗 attempts，等冷却结束后自然重试。
    state = cs_agent.breaker_state()
    if state["open"] and not config.DRY_RUN:
        observe.count("dev.short_circuit")
        observe.event("dev.short_circuit", ticket=ticket_id, remain_s=state["remain_s"])
        return

    if not store.claim_ticket(ticket_id):
        return

    observe.count("dev.start")
    try:
        await asyncio.wait_for(
            asyncio.to_thread(dev_agent.work, ticket), timeout=config.DEV_TIMEOUT
        )
    except AgentBusy:
        # 上一轮的构建线程还没退出：退回队列，不算失败也不算次数
        store.update_ticket(ticket_id, status="accepted")
        observe.count("dev.deferred")
        return
    except asyncio.TimeoutError:
        _fail_ticket(ticket_id, f"构建超过 {config.DEV_TIMEOUT:g}s 仍未结束")
        return
    except Exception as exc:  # 研发挂掉不能拖死调度
        # 同一次 401 会同时打到客服与研发：两边的失败都计入同一个熔断器，
        # 这样「模型不可用」是一个状态，而不是两个模块各自数次数。
        cs_agent.note_model_result(False, f"dev {type(exc).__name__}: {exc}")
        log.warning("研发处理 %s 失败：%s: %s", ticket_id, type(exc).__name__, exc)
        _fail_ticket(ticket_id, f"研发调用失败：{type(exc).__name__}: {exc}"[:200])
        return

    row = _find_ticket(ticket_id)
    if row is None:
        return
    status = row.get("status")
    if status == "in_progress":
        # 跑完了但工单没动：模型没调 finish_ticket / block_ticket
        _fail_ticket(ticket_id, "研发没有交付也没说明原因就结束了")
    elif status == "delivered":
        cs_agent.note_model_result(True)
        _verify_delivery(ticket_id, row)


# ── 后台阶段 ③：把结果翻译成客户听得懂的一句话 ─────────────────────
def _pending_announce() -> List[Any]:
    """已交付/已卡住、但还没告诉客户的工单（最老的先播）。"""
    out = []
    for row in store.tickets():
        if row.get("announced"):
            continue
        if row.get("status") == "delivered":
            out.append((row, "delivered"))
        elif row.get("status") == "blocked":
            out.append((row, "blocked"))
    return out[:1]


async def _announce_tickets() -> None:
    """研发不发言（总纲 2.0）：交付与卡住都由客服翻译成客户听得懂的一句话。"""
    items = _pending_announce()
    if not items:
        return
    row, kind = items[0]
    ticket_id = str(row["id"])

    if kind == "delivered":
        delivery = str(row.get("delivery") or "")
        if not (config.DELIVERABLES_DIR / delivery).is_file():
            # 播报前文件没了：宁可标 blocked 让客服问一句，也不能给死链接
            store.update_ticket(
                ticket_id, status="blocked", comment="交付件在播报前丢失，需要重新出包", announced=False
            )
            observe.event("announce.missing", ticket=ticket_id, delivery=delivery)
            log.warning("工单 %s 交付件 %s 在播报前丢失", ticket_id, delivery)
            return

    try:
        text = await asyncio.wait_for(
            asyncio.to_thread(cs_agent.announce, row, kind), timeout=config.CS_TIMEOUT
        )
    except AgentBusy:
        observe.count("announce.deferred")
        return
    except asyncio.TimeoutError:
        observe.count("announce.timeout")
        log.warning("播报 %s 超时，改用兜底文案", ticket_id)
        text = ""
    except Exception as exc:
        log.warning("播报 %s 失败：%s: %s", ticket_id, type(exc).__name__, exc)
        observe.count("announce.failed")
        text = ""

    if not text or cs_agent.is_skip(text):
        if kind == "delivered":
            text = "您要的东西已经做好了，产品包就在下面，点一下就能下载。"
        else:
            text = "您的需求还有一点需要确认，我马上整理成问题发您。"

    store.append(
        "cs",
        config.CS_NAME,
        text,
        ticket=ticket_id,
        # 播报只能落到工单主人的帖子里：其他客户不应该看到别人的交付
        client=str(row.get("owner") or ""),
        # 交付物：客户下载到的就是产品包压缩包
        file=str(row.get("delivery") or "") if kind == "delivered" else "",
        # 产品包目录名：前端拼「在线试用」地址用
        package=str(row.get("package") or "") if kind == "delivered" else "",
    )
    store.update_ticket(ticket_id, announced=True)
    observe.count("announce.sent")
    observe.event("announce.sent", ticket=ticket_id, result=kind)


# ── 调度：三段各自一条队列，超时/退避/心跳都在 scheduler 里 ──────────
def build_jobs() -> List[scheduler.Job]:
    """后台阶段清单。加一个阶段 = 这里加一行，其他地方不用动。"""
    return [
        scheduler.Job(
            "reply", _drain_pending, config.MONITOR_INTERVAL, timeout=config.CS_TIMEOUT + 30
        ),
        scheduler.Job("build", _build_tickets, 1.0, timeout=config.DEV_TIMEOUT + 60),
        scheduler.Job(
            "announce", _announce_tickets, 1.0, timeout=config.CS_TIMEOUT + 30
        ),
    ]


_runner = scheduler.Scheduler(build_jobs())


@contextlib.asynccontextmanager
async def lifespan(app: Starlette):
    config.ensure_dirs()
    log.warning("BAT 已启动 v%s：%s", config.VERSION, config.describe())
    observe.event("server.start", version=config.VERSION, pid=os.getpid(), workers=config.WORKERS)
    # 启动恢复：上一进程被强杀时留下的 in_progress，全部退回排队
    for ticket_id in store.recover_in_progress(
        None, reason="服务重启，上一轮构建中断，已重新排队"
    ):
        observe.count("ticket.recovered")
        observe.event("ticket.recovered", ticket=ticket_id, reason="restart")
        log.warning("工单 %s 因重启重新排队", ticket_id)
    if config.WORKERS:
        _runner.start()
    else:
        log.warning("后台队列未启动（BAT_WORKERS=0）：本进程只提供 HTTP")
    try:
        yield
    finally:
        await _runner.stop()
        observe.event("server.stop", version=config.VERSION)


# ── 页面 ────────────────────────────────────────────────────────────
async def index(request: Request) -> HTMLResponse:
    html = (config.WEB_DIR / "index.html").read_text(encoding="utf-8")
    # 开发期页面改得很勤，强制不缓存：否则刷新了还是旧界面
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


# ── API ─────────────────────────────────────────────────────────────
def _public(message: Dict[str, Any]) -> Dict[str, Any]:
    """对外只暴露前端需要的字段；hidden 的内部记录不出去。"""
    return {
        "id": int(message.get("id", 0)),
        "ts": message.get("ts", ""),
        "role": message.get("role", "system"),
        "author": message.get("author", ""),
        "content": message.get("content", ""),
        "ticket": message.get("ticket", ""),
        # 这条是回哪一条的（前端不用）：排查「客户说的话有没有人接」靠它
        "reply_to": int(message.get("reply_to") or 0),
        # 交付物：前端把它渲染成聊天框里的文件卡片
        "file": message.get("file", ""),
        # 产品包目录：有它就能在线试用
        "package": message.get("package", ""),
    }


def _since(request: Request) -> int:
    """since 的容错：负数、非数字、超大值都不该让轮询失败。"""
    try:
        return max(0, int(request.query_params.get("since", "0")))
    except (TypeError, ValueError):
        return 0


def _oldest_pending_s(rows: Optional[List[Dict[str, Any]]] = None) -> float:
    """最老的一条未回复消息等了多久（秒）。

    「pending: 3」看不出客户体验，这个数才答得了「他现在是不是已经等了十分钟」。
    """
    rows = store.pending_user_messages() if rows is None else rows
    oldest: Optional[float] = None
    for row in rows:
        try:
            stamp = datetime.fromisoformat(str(row.get("ts") or "")).timestamp()
        except ValueError:
            continue
        oldest = stamp if oldest is None else min(oldest, stamp)
    if oldest is None:
        return 0.0
    return round(max(0.0, time.time() - oldest), 1)


async def api_state(request: Request) -> JSONResponse:
    """网页轮询入口：只回增量消息 + 交付包清单 + 客服是否在处理。

    带 cid 就只回这个客户自己的帖子与工单；不带（curl / 调试）才回全量。
    """
    last_id = _since(request)
    client = request.query_params.get("cid")

    messages = store.all_messages(client)
    fresh = [
        m
        for m in messages
        if int(m.get("id", 0)) > last_id and not m.get("hidden")
    ]
    stats = store.ticket_stats(client)
    # 待回复只算这个客户自己的；pending_oldest_s 回答「他已经等了多久」
    mine = [
        m
        for m in store.pending_user_messages()
        if client is None or str(m.get("client") or "") == client
    ]
    payload: Dict[str, Any] = {
        "messages": [_public(m) for m in fresh],
        # 前端用它发现「服务端数据被重置」：lastId 大于 latest 时应该重拉全量
        "latest": max((int(m.get("id", 0)) for m in messages), default=0),
        "deliverables": store.deliverable_names(client),
        "pending": len(mine),
        "pending_oldest_s": _oldest_pending_s(mine),
        "tickets": stats,
        "agent": cs_agent.status(),
    }
    # 客服记忆是全局的，但网页上的工单进度必须只看自己的
    payload["agent"]["ticket_stats"] = stats
    payload["agent"]["tickets"] = sum(stats.values())
    if last_id <= 0:
        payload["meta"] = {
            "team": "BoxAgentTeam",
            "cs": config.CS_NAME,
            "model": config.CS_MODEL,
            "version": config.VERSION,
            "max_message_chars": config.MAX_MESSAGE_CHARS,
        }
    return JSONResponse(payload)


async def api_post_message(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        observe.count("http.bad_json")
        return JSONResponse({"error": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "请求体必须是 JSON 对象"}, status_code=400)

    content = str(body.get("content") or "").strip()
    author = str(body.get("author") or "客户").strip()[:20] or "客户"
    # 探针：只验证 HTTP 契约，不进后台队列、不进客户帖子
    probe = bool(body.get("probe"))
    # cid 是浏览器本地生成的客户身份：没有它，消息就没法归属，
    # 所有匿名客户会看到彼此的帖子——宁可拒绝，也不收无主的消息
    client = str(body.get("cid") or "").strip()[:64]
    if not content:
        return JSONResponse({"error": "content 不能为空"}, status_code=400)
    if not client:
        observe.count("http.no_cid")
        return JSONResponse({"error": "缺少 cid：请带上浏览器本地身份"}, status_code=400)
    if len(content) > config.MAX_MESSAGE_CHARS:
        observe.count("http.too_long")
        return JSONResponse(
            {"error": f"单条消息最多 {config.MAX_MESSAGE_CHARS} 字"},
            status_code=413,
        )

    message = store.append(
        "user", author, content, client=client, hidden=probe, probe=probe
    )
    observe.count("http.probe" if probe else "http.message")
    observe.event(
        "message.in", msg=int(message["id"]), cid=client, chars=len(content), probe=probe or None
    )
    return JSONResponse({"message": _public(message)}, status_code=201)


async def api_health(request: Request) -> JSONResponse:
    """运维视角的一页纸：跑的是什么、队列活着吗、积压多少、错了多少次。"""
    snap = observe.snapshot(recent=0)
    return JSONResponse(
        {
            **config.describe(),
            **cs_agent.status(),
            **dev_agent.status(),
            "uptime_s": snap["uptime_s"],
            "pid": snap["pid"],
            "queues_running": _runner.running(),
            "queues": snap["queues"],
            "breaker": cs_agent.breaker_state(),
            "counters": snap["counters"],
            "pending": len(store.pending_user_messages()),
            "pending_oldest_s": _oldest_pending_s(),
            "tickets": store.ticket_stats(),
            "messages": len(store.all_messages()),
        }
    )


async def api_diag(request: Request) -> JSONResponse:
    """链路诊断：队列入参 + 最近事件 + 耗时分布，按 cid 过滤即可追一条链。"""
    client = request.query_params.get("cid") or ""
    try:
        num = int(request.query_params.get("n", "40"))
    except ValueError:
        num = 40
    snap = observe.snapshot(recent=max(1, min(num, 200)), cid=client)
    snap.update(
        {
            "version": config.VERSION,
            "queues_running": _runner.running(),
            "breaker": cs_agent.breaker_state(),
            "pending": len(store.pending_user_messages()),
            "pending_oldest_s": _oldest_pending_s(),
            "tickets": store.ticket_stats(client or None),
            "trace_file": str(config.TRACE_FILE),
            "trace_bytes": config.TRACE_FILE.stat().st_size if config.TRACE_FILE.is_file() else 0,
        }
    )
    return JSONResponse(snap)


# ── 交付（研发团队 → 客户，经由同一网页）────────────────────────────
async def api_upload_deliverable(request: Request) -> JSONResponse:
    form = await request.form()
    upload = form.get("file")
    filename = getattr(upload, "filename", "") or ""
    if not filename:
        return JSONResponse({"error": "缺少 file 字段"}, status_code=400)

    name = Path(filename).name
    data = await upload.read()
    if len(data) > config.MAX_UPLOAD_BYTES:
        observe.count("http.upload_reject")
        return JSONResponse(
            {"error": f"文件超过 {config.MAX_UPLOAD_BYTES // (1024 * 1024)}MB 上限"},
            status_code=413,
        )
    if not data:
        return JSONResponse({"error": "文件是空的"}, status_code=400)
    config.ensure_dirs()
    (config.DELIVERABLES_DIR / name).write_bytes(data)
    store.append("system", "系统", f"交付包已上架：{name}")
    observe.count("upload.ok")
    observe.event("upload.ok", name=name, bytes=len(data))
    return JSONResponse({"name": name, "size": len(data)}, status_code=201)


async def download_deliverable(request: Request) -> Any:
    name = request.path_params["name"]
    path = store.resolve_deliverable(name)
    if path is None:
        return JSONResponse({"error": "交付包不存在"}, status_code=404)
    observe.count("download.ok")
    return FileResponse(path, filename=name)


async def serve_package(request: Request) -> Any:
    """在线试用：把产品包目录当只读静态站点伺服（入口是 index.html）。"""
    pkg = str(request.path_params.get("pkg") or "")
    rel = str(request.path_params.get("file_path") or "") or "index.html"
    root = (config.PACKAGES_DIR / pkg).resolve()
    # 只允许在 PACKAGES_DIR 下的这一级目录里取文件
    if config.PACKAGES_DIR.resolve() not in root.parents:
        return JSONResponse({"error": "产品包不存在"}, status_code=404)
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        return JSONResponse({"error": "产品包不存在"}, status_code=404)
    if target.is_dir():
        target = target / "index.html"
    if not target.is_file():
        return JSONResponse({"error": "文件不存在"}, status_code=404)
    return FileResponse(
        target, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
    )


routes = [
    Route("/", index, methods=["GET"]),
    Route("/api/state", api_state, methods=["GET"]),
    Route("/api/messages", api_post_message, methods=["POST"]),
    Route("/api/deliverables", api_upload_deliverable, methods=["POST"]),
    Route("/deliverables/{name:path}", download_deliverable, methods=["GET"]),
    Route("/packages/{pkg}", serve_package, methods=["GET"]),
    Route("/packages/{pkg}/{file_path:path}", serve_package, methods=["GET"]),
    Route("/api/health", api_health, methods=["GET"]),
    Route("/api/diag", api_diag, methods=["GET"]),
]

app = Starlette(routes=routes, lifespan=lifespan)
