"""2.2 研发节点：一个 Dev Agent，产出**能直接用的网页软件**（产品包）。

总纲 2.0 通讯纪律的纪律在这里被执行：

- **看不到用户**：本模块不 import store、不读 messages.jsonl，唯一输入是工单字段；
- **不能回复用户**：本模块不 import 任何消息写入接口，想说给客户的话只能写进
  工单的 comment（内部备注），由 2.1 前台客服转达；
- **只能交付**：产物必须落到产品包目录（data/packages/<工单>/），整目录打包后
  才交给客户；需求说明书之类的内部文稿落 data/internal/，永不外发。

能力边界靠 import 表达：谁想让研发说话，得先改这里的 import —— 那就是破口。
"""

from __future__ import annotations

import html as html_lib
import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from swarms import Agent

from bat import config, desk, observe
from bat.agent_io import AgentBusy, clean_text, turn_finished
from bat.quiet import silence

SYSTEM_PROMPT = (
    "你是 BoxAgentTeam（BAT）的研发工程师，负责把一张工单做成**客户拿到就能用的网页软件**。\n"
    "你只能看到工单里的字段：工单号、使用者、要解决的问题、期望形态、客户补充。\n"
    "你看不到客户、看不到网页，也不能给客户发消息；有疑问只能写进工单备注，由客服转达。\n"
    "交付物是「产品包」——一个目录，客户下载后或在线打开就能用，不是给人读的文档：\n"
    "- 必须有 index.html 作为入口；样式脚本可以内联，也可以另写 style.css / app.js，"
    f"整包最多 {config.DEV_MAX_FILES} 个文件；\n"
    "- 纯静态：不要构建步骤、不要后端、不要联网接口、不要引 CDN（环境可能断网），"
    "图标用字符或内联 SVG；\n"
    "- 数据用 localStorage 存在浏览器里，刷新不丢；\n"
    "- 中文界面，手机竖屏也能用（加 viewport，布局自适应）；\n"
    "- 只实现工单点明的核心功能，不做扩展，宁可小而完整、点了就能跑；\n"
    "- 不要交需求说明书、设计稿、开发计划给客户；想记笔记就 write_note，那是内部的；\n"
    "- 工单里有「客户补充」说明上一版被打回，必须逐条落实；返工是改同一个产品包，"
    "write_file 写同名文件就是覆盖；\n"
    "- 细节没定就按最常见做法先给一版能用的，不要停下来问；\n"
    "- 交付顺序固定：先 write_file（若干次），最后 finish_ticket；\n"
    "- 只有连「给谁用」「要解决什么问题」都无法判断时，才调用 block_ticket。"
)

_init_lock = threading.Lock()
_call_lock = threading.Lock()
_agent: Optional[Agent] = None
# 当前处理的工单号：工具签名里不要求模型重复工单号（它常写错），由 work() 注入
_current_ticket = ""
# 本次构建的工具调用痕迹：交付时原样写进 data/internal/<工单号>-build.json
_trace: List[Dict[str, Any]] = []

log = logging.getLogger("bat")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _ticket_id() -> str:
    return _current_ticket


def _record(tool: str, ok: bool, **detail: Any) -> None:
    """记一次工具调用。凭据必须由工具本身产生，不能事后凭记忆补写。"""
    _trace.append({"ts": _now(), "tool": tool, "ok": ok, **detail})


# ── 工具：研发能做的全部事情 ────────────────────────────────────────
def write_file(path: str, content: str) -> str:
    """往产品包里写一个文件（客户最终拿到的就是这个包）。

    Args:
        path: 包内相对路径，例如 index.html、app.js、assets/logo.svg
        content: 文件全文；纯静态网页，不要引用外网资源

    Returns:
        写入结果（成功返回相对路径，失败返回以「写不了」开头的说明）
    """
    result = desk.write_file(_ticket_id(), path, content)
    ok = not str(result).startswith("写不了")
    _record("write_file", ok, path=str(path), chars=len(str(content or "")), result=result)
    if not ok:
        observe.count("dev.write_reject")
        observe.event("dev.write_reject", ticket=_ticket_id(), path=str(path), reason=str(result)[:120])
    return result


def write_note(name: str, content: str) -> str:
    """写内部文稿（需求说明书、设计笔记）。内部保存，不交付给客户。

    Args:
        name: 文件名，例如 需求说明书.md
        content: 正文

    Returns:
        落盘的文件名
    """
    name_on_disk = desk.write_note(_ticket_id(), name, content)
    _record("write_note", True, path=name_on_disk, chars=len(str(content or "")))
    return name_on_disk


def finish_ticket(ticket_id: str, summary: str) -> str:
    """工单完成时调用：把产品包目录打成 zip 交给客户。包里没文件时不能交。

    Args:
        ticket_id: 工单号，例如 BAT-20261207-01
        summary: 给客服看的一句话摘要（客户看不到），说明这版做了什么

    Returns:
        结果说明
    """
    row = desk.deliver(ticket_id, summary)
    if row is None:
        _record("finish_ticket", False, ticket=ticket_id, reason="package empty")
        return (
            f"交付失败：产品包里还没有任何文件。请先 write_file 写 index.html，"
            f"再调用 finish_ticket"
        )
    _record(
        "finish_ticket",
        True,
        ticket=ticket_id,
        delivery=row.get("delivery"),
        files=desk.package_files(ticket_id),
    )
    observe.count("dev.delivered")
    observe.event(
        "dev.delivered",
        ticket=ticket_id,
        delivery=row.get("delivery"),
        files=len(desk.package_files(ticket_id)),
    )
    return (
        f"工单 {ticket_id} 已交付，产品包 {row.get('delivery')}"
        f"（共 {len(desk.package_files(ticket_id))} 个文件）"
    )


def block_ticket(ticket_id: str, reason: str) -> str:
    """只有连「给谁用」「要解决什么问题」都无法判断时才调用。

    细节缺失不是卡单的理由：那种情况应该先按常见做法做一版。

    Args:
        ticket_id: 工单号
        reason: 缺什么信息或为什么做不了，一句话

    Returns:
        结果说明
    """
    row = desk.block(ticket_id, reason)
    if row is None:
        return f"工单 {ticket_id} 不存在，未更新"
    _record("block_ticket", True, ticket=ticket_id, reason=reason)
    observe.count("dev.blocked")
    observe.event("dev.blocked", ticket=ticket_id, reason=str(reason)[:120])
    return f"工单 {ticket_id} 已标记 blocked"


# ── Agent 生命周期 ──────────────────────────────────────────────────
def get_agent() -> Agent:
    global _agent
    if _agent is not None:
        return _agent
    with _init_lock:
        if _agent is None:
            silence()
            _agent = Agent(
                agent_name="Dev",
                agent_description="BoxAgentTeam 研发：读工单，做出能用的产品包",
                system_prompt=SYSTEM_PROMPT,
                model_name=config.DEV_MODEL,
                max_loops=config.DEV_MAX_LOOPS,
                temperature=config.DEV_TEMPERATURE,
                tools=[write_file, write_note, finish_ticket, block_ticket],
                stopping_condition=turn_finished,
                output_type="final",
                reasoning_prompt_on=False,
                print_on=False,
                verbose=False,
                autosave=False,
            )
        return _agent


def work(ticket: Dict[str, Any]) -> str:
    """处理一张工单。同步函数，调用方丢线程池。

    请求方必须在调用前 claim 过这张工单（accepted → in_progress），
    本函数不负责抢单，也不负责失败重试。
    """
    global _current_ticket, _trace
    ticket_id = str(ticket.get("id") or "")
    feedback = [str(x) for x in (ticket.get("feedback") or []) if str(x).strip()]
    extra = ""
    if feedback:
        extra += "\n客户补充（客服转达，必须采纳）：\n" + "\n".join(
            f"- {line}" for line in feedback
        )
    existing = desk.package_files(ticket_id)
    if existing:
        extra += (
            "\n上一版产品包已有这些文件（本次是返工：改它们，写同名文件即覆盖）：\n"
            + "\n".join(f"- {name}" for name in existing)
        )
    task = (
        "工单（这是你的全部输入，除此之外你什么都不知道）：\n"
        f"- 工单号：{ticket_id}\n"
        f"- 使用者：{ticket.get('audience')}\n"
        f"- 要解决的问题：{ticket.get('need')}\n"
        f"- 期望形态：{ticket.get('delivery_form') or '未指定，按网页工具考虑'}\n"
        f"{extra}\n"
        "请做出产品包：先用 write_file 写 index.html（入口），需要时再补 style.css / app.js，"
        "最后 finish_ticket 交包。"
        "记得是能直接打开就用的网页，不是文档；细节没定就按常见做法先做一版，"
        "只有核心目标都无法判断时才 block_ticket。"
    )
    # 演练模式：不碰模型，直接走「写文件 → 打包」的工具链
    if config.DRY_RUN:
        return _dry_build(ticket_id, ticket, feedback)

    agent = get_agent()
    # 一个 Agent 实例一次只能跑一张单；抢不到锁就报忙，让调度层把工单退回队列。
    # 这一步比 _current_ticket 早：忙的时候不能动模块级状态，否则工具会写到错单上。
    if not _call_lock.acquire(blocking=False):
        observe.count("dev.busy")
        raise AgentBusy("研发正在构建上一张工单")
    _current_ticket = ticket_id
    _trace = []
    started = _now()
    began = time.time()
    output = ""
    try:
        with observe.span("dev.build", ticket=ticket_id, rework=bool(feedback)) as sp:
            output = agent.run(task)
            sp["ok"] = True
            sp["files"] = len(desk.package_files(ticket_id))
            return clean_text(output) if isinstance(output, str) else ""
    finally:
        # 凭据必须与交付同时落盘：就算抛异常，也要留下「这一轮倒底跑了什么」
        _write_build(
            ticket_id=ticket_id,
            started=started,
            began=began,
            feedback=feedback,
            output=output if isinstance(output, str) else "",
        )
        _current_ticket = ""
        _call_lock.release()


def _dry_build(ticket_id: str, ticket: Dict[str, Any], feedback: List[str]) -> str:
    """演练模式的产品包：真的写文件、真的打包，只是内容由模板生成。

    价值不在这个网页本身，而在于能让 write_file → zip → 播报 → 卡片
    这一段在模型不可用时被完整验证（401 当天就是靠它把链路跑完的）。
    """
    global _current_ticket, _trace
    if not _call_lock.acquire(blocking=False):
        observe.count("dev.busy")
        raise AgentBusy("研发正在构建上一张工单")
    _current_ticket = ticket_id
    _trace = []
    started = _now()
    began = time.time()
    output = ""
    try:
        with observe.span(
            "dev.build", ticket=ticket_id, rework=bool(feedback), dry=True
        ) as sp:
            need = html_lib.escape(str(ticket.get("need") or "产品包"))
            page = (
                '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                f"<title>{need}</title></head>"
                '<body style="margin:0;font-family:system-ui,sans-serif;padding:24px;line-height:1.7">'
                '<h1 style="font-size:20px">产品包已就绪</h1>'
                f"<p>工单：{html_lib.escape(ticket_id)}</p>"
                f"<p>需求：{need}</p>"
                "<p>这是演练模式（BAT_DRY_RUN=1）生成的最小入口，"
                "用来验证「写文件 → 打包 → 播报 → 下载」整条链路；"
                "关掉演练模式后，同样的链路由模型真正实现需求。</p>"
                "</body></html>"
            )
            write_file("index.html", page)
            output = finish_ticket(ticket_id, "演练模式：最小产品包")
            sp["ok"] = True
            sp["files"] = len(desk.package_files(ticket_id))
            return output
    finally:
        _write_build(
            ticket_id=ticket_id,
            started=started,
            began=began,
            feedback=feedback,
            output=output,
        )
        _current_ticket = ""
        _call_lock.release()


def _write_build(
    ticket_id: str, started: str, began: float, feedback: List[str], output: str
) -> None:
    """把这一轮构建的凭据写进 data/internal/<工单号>-build.json。"""
    try:
        row = desk.get_ticket(ticket_id) or {}
        desk.write_build(
            ticket_id,
            {
                "ticket": ticket_id,
                "model": config.DEV_MODEL,
                "agent": "Dev",
                "started": started,
                "finished": _now(),
                "duration_s": round(time.time() - began, 1),
                "attempts": int(row.get("attempts") or 0),
                "rework": bool(feedback),
                "feedback": feedback,
                "tool_calls": list(_trace),
                "status_after": str(row.get("status") or ""),
                "delivery": str(row.get("delivery") or ""),
                "files": desk.package_files(ticket_id),
                "model_output": str(output)[:800],
            },
        )
    except Exception as exc:  # 凭据写失败不能拖垮交付
        log.warning("构建凭据写入失败 %s：%s: %s", ticket_id, type(exc).__name__, exc)


def status() -> Dict[str, Any]:
    """给健康检查看的状态快照。"""
    agent = _agent
    turns = 0
    if agent is not None:
        try:
            turns = len(agent.short_memory.conversation_history)
        except Exception:  # pragma: no cover - 库内部结构变化时不影响服务
            turns = 0
    return {
        "dev_agent": "Dev",
        "dev_model": config.DEV_MODEL,
        "dev_ready": agent is not None,
        "dev_busy": _call_lock.locked(),
        "dev_memory_turns": turns,
    }
