"""网页端 = 总纲里的「公共通讯工具」，也是用户与研发团队之间唯一的隔离边界。

职责划分：
- HTTP 层：贴吧式页面、消息收发、交付包下载；
- 监控循环：后台扫描未回复的客户消息，交给 2.1 前台客服 Agent，再把回复写回消息流。

客服调用是同步阻塞的（swarms Agent），所以丢进线程池，别卡住网页。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Route

from bat import config, cs_agent, dev_agent, store

log = logging.getLogger("bat")


# ── 后台监控：客服的第一时间回复靠它 ────────────────────────────────
async def _drain_pending() -> None:
    """把还没人认领的客户消息逐条交给常驻客服 Agent。"""
    for pending in store.pending_user_messages():
        message_id = int(pending["id"])
        # 归属跟着消息走：回复只能出现在提问者的帖子里
        client = str(pending.get("client") or "")
        try:
            text = await asyncio.to_thread(cs_agent.handle, pending)
            if not text or cs_agent.is_skip(text):
                # Agent 自己判断这条不必回：认领掉，但不在消息流里显示
                store.append(
                    "system", "系统", "", reply_to=message_id, hidden=True, client=client
                )
                continue
            store.append(
                "cs", config.CS_NAME, text, reply_to=message_id, client=client
            )
        except Exception as exc:  # 模型抖动不能把常驻服务带崩
            attempts = store.note_failure(message_id)
            log.warning(
                "客服回复失败（第 %s/%s 次）#%s：%s: %s",
                attempts,
                config.CS_RETRY,
                message_id,
                type(exc).__name__,
                exc,
            )
            if attempts >= config.CS_RETRY:
                # 认领掉这条消息，否则监控循环会一直重试同一条烧钱
                store.append(
                    "system",
                    "系统",
                    cs_agent.fallback(exc),
                    reply_to=message_id,
                    client=client,
                )


# ── 后台调度：应答 / 开工 / 播报 三条队列 ──────────────────────────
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
    if attempts >= config.DEV_RETRY:
        store.update_ticket(
            ticket_id, status="blocked", comment=reason, attempts=attempts
        )
        log.warning("工单 %s 放弃（第 %s 次）：%s", ticket_id, attempts, reason)
    else:
        store.update_ticket(ticket_id, status="accepted", attempts=attempts)
        log.warning("工单 %s 回退重试（第 %s 次）：%s", ticket_id, attempts, reason)


async def _build_tickets() -> None:
    """把 accepted 工单交给 2.2 研发。一次一张，串行，抢不到就算了。"""
    for ticket in store.tickets(status="accepted")[:1]:
        ticket_id = str(ticket["id"])
        if not store.claim_ticket(ticket_id):
            continue
        try:
            await asyncio.to_thread(dev_agent.work, ticket)
        except Exception as exc:  # 研发挂掉不能拖死调度
            log.warning("研发处理 %s 失败：%s: %s", ticket_id, type(exc).__name__, exc)
            _fail_ticket(ticket_id, f"研发调用失败：{type(exc).__name__}")
            continue

        row = _find_ticket(ticket_id)
        if row is None:
            continue
        status = row.get("status")
        delivery = str(row.get("delivery") or "")
        if status == "in_progress":
            # 跑完了但工单没动：模型没调 finish_ticket / block_ticket
            _fail_ticket(ticket_id, "研发没有交付也没说明原因就结束了")
        elif status == "delivered" and not (
            config.DELIVERABLES_DIR / delivery
        ).is_file():
            # 声称交付但产物不在：按失败处理，不能把空包播报给客户
            _fail_ticket(ticket_id, f"研发声称交付了 {delivery}，但产物文件不存在")


def _pending_announce() -> list:
    """已交付/已卡住、但还没告诉客户的工单。"""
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
    try:
        text = await asyncio.to_thread(cs_agent.announce, row, kind)
    except Exception as exc:
        log.warning("播报 %s 失败：%s: %s", ticket_id, type(exc).__name__, exc)
        text = ""

    if not text or cs_agent.is_skip(text):
        if kind == "delivered":
            text = f"您要的东西已经做好了，产品包就在下面，点一下就能下载。"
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


async def _loop(step) -> None:
    """三个队列各自的循环：一个卡住不影响其他两个。"""
    while True:
        try:
            await step()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - 兜底
            log.warning(
                "后台循环 %s 异常：%s: %s",
                getattr(step, "__name__", step),
                type(exc).__name__,
                exc,
            )
        await asyncio.sleep(config.MONITOR_INTERVAL)


@contextlib.asynccontextmanager
async def lifespan(app: Starlette):
    config.ensure_dirs()
    log.warning("BAT 已启动：%s", config.describe())
    tasks = [
        asyncio.create_task(_loop(_drain_pending)),
        asyncio.create_task(_loop(_build_tickets)),
        asyncio.create_task(_loop(_announce_tickets)),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task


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
        # 交付物：前端把它渲染成聊天框里的文件卡片
        "file": message.get("file", ""),
        # 产品包目录：有它就能在线试用
        "package": message.get("package", ""),
    }


async def api_state(request: Request) -> JSONResponse:
    """网页轮询入口：只回增量消息 + 交付包清单 + 客服是否在处理。

    带 cid 就只回这个客户自己的帖子与工单；不带（curl / 调试）才回全量。
    """
    try:
        last_id = int(request.query_params.get("since", "0"))
    except ValueError:
        last_id = 0
    client = request.query_params.get("cid")

    messages = store.all_messages(client)
    fresh = [
        m
        for m in messages
        if int(m.get("id", 0)) > last_id and not m.get("hidden")
    ]
    stats = store.ticket_stats(client)
    payload: Dict[str, Any] = {
        "messages": [_public(m) for m in fresh],
        # 前端用它发现「服务端数据被重置」：lastId 大于 latest 时应该重拉全量
        "latest": max((int(m.get("id", 0)) for m in messages), default=0),
        "deliverables": store.deliverable_names(client),
        "pending": len(
            [
                m
                for m in store.pending_user_messages()
                if client is None or str(m.get("client") or "") == client
            ]
        ),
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
        }
    return JSONResponse(payload)


async def api_post_message(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "请求体不是合法 JSON"}, status_code=400)

    content = str(body.get("content") or "").strip()
    author = str(body.get("author") or "客户").strip()[:20] or "客户"
    # cid 是浏览器本地生成的客户身份，不在前端就强制要求：没有它就没法归属
    client = str(body.get("cid") or "").strip()[:64]
    if not content:
        return JSONResponse({"error": "content 不能为空"}, status_code=400)
    if len(content) > config.MAX_MESSAGE_CHARS:
        return JSONResponse(
            {"error": f"单条消息最多 {config.MAX_MESSAGE_CHARS} 字"},
            status_code=413,
        )

    message = store.append("user", author, content, client=client)
    return JSONResponse({"message": _public(message)}, status_code=201)


async def api_health(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            **config.describe(),
            **cs_agent.status(),
            **dev_agent.status(),
            "pending": len(store.pending_user_messages()),
            "tickets": store.ticket_stats(),
            "messages": len(store.all_messages()),
        }
    )


# ── 交付（研发团队 → 客户，经由同一网页）────────────────────────────
async def api_upload_deliverable(request: Request) -> JSONResponse:
    form = await request.form()
    upload = form.get("file")
    filename = getattr(upload, "filename", "") or ""
    if not filename:
        return JSONResponse({"error": "缺少 file 字段"}, status_code=400)

    name = Path(filename).name
    data = await upload.read()
    config.ensure_dirs()
    (config.DELIVERABLES_DIR / name).write_bytes(data)
    store.append("system", "系统", f"交付包已上架：{name}")
    return JSONResponse({"name": name, "size": len(data)}, status_code=201)


async def download_deliverable(request: Request) -> Any:
    name = request.path_params["name"]
    path = store.resolve_deliverable(name)
    if path is None:
        return JSONResponse({"error": "交付包不存在"}, status_code=404)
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
]

app = Starlette(routes=routes, lifespan=lifespan)
