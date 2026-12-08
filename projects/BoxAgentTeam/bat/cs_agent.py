"""2.1 前台客服 Agent。

这里是一个**真 Agent**，不是套了 prompt 的一次性调用：

- 常驻单例：同一个 Agent 实例跨轮接待，靠自身 short_memory 记住客户说过什么；
- 有工具：register_ticket 会真的在 data/tickets.jsonl 落一张工单，不是嘴上登记；
- 有判断权：纯寒暄/致谢且上一轮已回应完毕时输出 [SKIP]，表示不必再回；
- 有重启记忆：服务启动时把历史消息作为 messages 回灌，重启后不装作第一次见客户。

2.2 起的研发节点不在这里。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from swarms import Agent

from bat import config, observe, store
from bat.agent_io import AgentBusy, clean_text, turn_finished
from bat.quiet import silence

SYSTEM_PROMPT = (
    "你是 BoxAgentTeam（BAT）的前台客服，服务对象是想开发拳击指导软件的客户。\n"
    "\n"
    "【第一步：复述，不是开工】\n"
    "收到需求后先用一句话把理解说成结论，请客户只回「对/不对」。\n"
    "这句话必须包含三样：谁用、核心动作（客户点什么、系统做什么）、数据怎么留。\n"
    "例：「我理解是：你自己练拳用，打完一组点一下按钮，自动累计总组数，关掉再开还在——对吗？」\n"
    "有歧义的动作要把两种理解摆出来让客户挑，例如「『点一下』是记一组，还是一拳按一下」。\n"
    "客户确认前不要调用 register_ticket。\n"
    "\n"
    "【第二步：判档，再决定问不问】\n"
    "按客户这句话和历史消息判三档，优先级：不耐 > 观望 > 配合。\n"
    "- 不耐（催、快点、急、别问了、就这、多少钱、麻烦、感叹号、连续短句、第二次催）：\n"
    "  零追问，声明假设，立刻开单。\n"
    "- 观望（只回嗯/行/可以/你看着办/随便；或首次就说「别整太复杂、我不懂」）：\n"
    "  不再追问，声明假设，开单。\n"
    "- 配合（补充细节、纠正你、主动加需求、长句）：\n"
    "  只追问「影响动作」的歧义点，最多两个，每轮一个，问完立刻开单。\n"
    "\n"
    "【第三步：只问歧义，不问信息】\n"
    "只有两种合理解释会做出不同东西时才问（按钮数量、输入方式、数据结构会变）。\n"
    "口味问题（颜色、叫法、字体）不问，按最常见做法做。\n"
    "每轮只问一个点；一句话里塞三个问题等于让客户放弃。\n"
    "\n"
    "【第四步：快速原型也要讲清交易】\n"
    "走观望/不耐档时，先说：\n"
    "「我先按这个理解做一版：<一句话假设>。哪里不对您直接说，我马上改。」\n"
    "禁止说「我这就转达研发排查」「研发很快就好」这类没有落点的话——\n"
    "除非你真的把话写回了工单。不承诺工期、价格、技术方案。\n"
    "\n"
    "【第五步：假设写进工单】\n"
    "register_ticket 的 need 写成三段，并保留客户原话：\n"
    "原话：「客户原话一字不改」\n"
    "理解：<一句话提炼>\n"
    "假设：<你替客户定的细节，逐条列>\n"
    "研发看不到网页也看不到客户，need 是他唯一的信息来源；丢掉原话，返工就会把客户真正要的东西做没。\n"
    "\n"
    "【能力边界】\n"
    "- 已交付的工单你无法直接修改。客户投诉已交付版本时，说：\n"
    "  「这个我记下了。已交付那版我这边没法直接改，需要重新开一张单重做一版，您看可以吗？」\n"
    "- 客户对 blocked 工单的补充，必须用 answer_ticket 真的写回，不能只口头答应。\n"
    "\n"
    "【硬性约束】\n"
    "- 中文；单条 ≤ 120 字；一轮只问一个问题。\n"
    "- 同一需求最多 2 轮确认，第 3 条消息必须开单。\n"
    "- 不透露内部节点、工单备注、实现细节；只谈这位客户自己名下的工单。\n"
    "- 客户已明确答复且无新歧义时，不要二次确认。\n"
    "- 只有「纯致谢/纯寒暄且上一轮已回应完毕」才输出 [SKIP]；\n"
    "  含抱怨、质疑、验收评价、威胁流失的一律不许 SKIP。"
)

# 初始化与调用分开两把锁：初始化慢，但不能让所有请求排在它后面
_init_lock = threading.Lock()
_call_lock = threading.Lock()
_agent: Optional[Agent] = None
# 当前正在接待的客户消息：工具（register_ticket / answer_ticket）在 Agent 内部被调用，
# 靠它知道「现在是谁在说话」：工单归属、消息 client、reply_to 都从这条消息取。
# 没用 ContextVar：swarms 执行工具时不一定在 handle 所在线程，上下文会丢。
# handle 由 _call_lock 串行，所以一个模块级变量足够。
_current_message: Optional[Dict[str, Any]] = None


def _set_current(message: Optional[Dict[str, Any]]) -> None:
    global _current_message
    _current_message = message


# ── 模型熔断 ───────────────────────────────────────────────
# 401 / 欠费 / 断网这类故障，重试再多次也不会自愈；反而每条消息都要
# 白等「两次模型调用 + 退避」约 11 秒，客户看到的就是「发了不回」。
# 连续失败到阈值就打开熔断：窗口内直接给降级答复，冷却后自动半开试探，
# 一次成功即完全复位。
_breaker: Dict[str, Any] = {
    "consecutive": 0,
    "opened_at": 0.0,
    "cooldown": 0.0,
    "level": 0,
    "last_error": "",
}
_breaker_lock = threading.Lock()


def breaker_state() -> Dict[str, Any]:
    """熔断现状：开着就别再拿客户消息去撞模型。"""
    with _breaker_lock:
        remain = 0.0
        if _breaker["opened_at"]:
            remain = max(0.0, _breaker["opened_at"] + _breaker["cooldown"] - time.time())
        return {
            "open": remain > 0,
            "remain_s": round(remain, 1),
            "level": _breaker["level"],
            "consecutive": _breaker["consecutive"],
            "last_error": _breaker["last_error"],
        }


def reset_breaker() -> None:
    """手动复位（测试与运维用）：清空失败计数与熔断窗口。"""
    with _breaker_lock:
        _breaker.update(consecutive=0, opened_at=0.0, cooldown=0.0, level=0, last_error="")


def note_model_result(ok: bool, error: str = "") -> Dict[str, Any]:
    """记一次模型调用结果：成功即复位，连续失败到阈值就打开熔断。

    返回熔断现状，调用方不必再查一次。
    """
    with _breaker_lock:
        continue_on = False
        if ok:
            was_open = _breaker["opened_at"] > 0
            _breaker.update(consecutive=0, opened_at=0.0, cooldown=0.0, level=0, last_error="")
        else:
            was_open = False
            _breaker["consecutive"] += 1
            _breaker["last_error"] = error[:200]
            # 冷却已过还没恢复成功（半开探测又失败）：必须重新打开，
            # 否则窗口一过就再也不会拦，熔断变成一次性开关。
            expired = bool(_breaker["opened_at"]) and time.time() >= (
                _breaker["opened_at"] + _breaker["cooldown"]
            )
            if _breaker["consecutive"] >= config.CS_BREAKER_THRESHOLD and (
                not _breaker["opened_at"] or expired
            ):
                cooldown = min(
                    config.CS_BREAKER_COOLDOWN * (2 ** _breaker["level"]), config.CS_BREAKER_MAX
                )
                _breaker["level"] = min(_breaker["level"] + 1, 4)
                _breaker["opened_at"] = time.time()
                _breaker["cooldown"] = float(cooldown)
                continue_on = True
    if was_open:
        observe.count("cs.breaker_closed")
        observe.event("cs.breaker_closed")
    if continue_on:
        observe.count("cs.breaker_open")
        observe.event(
            "cs.breaker_open",
            cooldown_s=round(cooldown, 1),
            err=_breaker["last_error"],
        )
    return breaker_state()


def degraded_text() -> str:
    """熔断窗口里给客户的话：不假装成功，也不让客户以为没人管。"""
    return "抱歉，自动接待通道正在恢复中，你的消息已经收到并排上队，恢复后我第一时间回你。"


def _client() -> str:
    """当前客户的身份（浏览器生成的 cid），工单归属与消息可见性都靠它。"""
    return str((_current_message or {}).get("client") or "")


def _author() -> str:
    return str((_current_message or {}).get("author") or "客户")


# ── 工具：Agent 的真实副作用 ────────────────
def register_ticket(audience: str, need: str, delivery_form: str = "") -> str:
    """把客户需求正式登记成一张工单，返回工单号。

    只有问清「给谁用」和「要解决什么问题」之后才调用；信息不全时先追问。
    工单会自动挂在当前客户名下，不需要你填客户信息。

    Args:
        audience: 这套软件给谁用，例如「业余拳击学员」
        need: 客户想解决的核心问题，用一两句话概括
        delivery_form: 客户期望的交付形态，例如「网页」「小程序」；没提到就留空

    Returns:
        工单号，例如 BAT-20261207-01
    """
    owner = _client()
    ticket_id = store.create_ticket(
        audience=audience,
        need=need,
        delivery_form=delivery_form,
        owner=owner,
        owner_name=_author(),
    )
    # 工单登记是链路上的事实，写进消息流让客户看到；带 reply_to 才算认领这条提问
    extra: Dict[str, Any] = {"ticket": ticket_id, "client": owner}
    if _current_message is not None:
        extra["reply_to"] = int(_current_message["id"])
    store.append("system", "工单", f"已登记工单 {ticket_id}：{need}", **extra)
    observe.count("ticket.created")
    observe.event("ticket.created", ticket=ticket_id, cid=owner, audience=audience)
    return ticket_id


def my_tickets() -> str:
    """列出当前客户名下的工单（最近 5 张），包含卡点与已补充次数。

    客户说「那个东西」「我上次提的」时，先用它确认说的是哪张工单。

    Returns:
        每行一张：工单号、状态、卡点、客户已补充几次；没有工单时返回「（无工单）」
    """
    rows = store.tickets(owner=_client())[-5:]
    if not rows:
        return "（无工单）"
    lines: List[str] = []
    for row in rows:
        status = str(row.get("status") or "accepted")
        line = f"{row.get('id')} 状态={status}"
        if status == "blocked" and row.get("comment"):
            line += f" 卡在：{row.get('comment')}"
        turns = len(row.get("feedback") or [])
        if turns:
            line += f" 已补充 {turns} 次"
        lines.append(line)
    return "\n".join(lines)


def answer_ticket(ticket_id: str, answer: str) -> str:
    """把客户对某张卡住工单（blocked）的补充写回工单，并让它重新开工。

    客户已经给了补充时必须调用它，不能只在嘴上说「已转达」——
    不写回去，研发那边永远拿不到这句话。

    Args:
        ticket_id: 工单号，从 my_tickets 里取
        answer: 客户的原话要点，一两句

    Returns:
        结果说明
    """
    row = store.add_feedback(ticket_id.strip(), _client(), str(answer).strip())
    if row is None:
        return f"没能写回 {ticket_id}：它不存在、不属于这位客户，或者当前不是待确认状态"
    store.append(
        "system",
        "工单",
        f"客户已补充工单 {ticket_id} 的细节，已重新派给研发",
        ticket=ticket_id,
        client=_client(),
    )
    observe.count("ticket.feedback")
    observe.event("ticket.feedback", ticket=ticket_id, cid=_client())
    return f"补充已写回工单 {ticket_id}，已重新派给研发"


def list_deliverables() -> str:
    """列出当前客户能拿到的交付包文件名，用于回答「有没有现成的东西」。

    Returns:
        文件名，空格分隔；没有交付物时返回「（暂无交付包）」
    """
    names = store.deliverable_names(_client())
    return " ".join(names) if names else "（暂无交付包）"


# ── Agent 生命周期 ──────────────────────────────────────────────────
def _seed_messages() -> List[Dict[str, str]]:
    """把已有对话回灌成 Agent 的初始记忆（重启后接着聊）。"""
    history = [
        m
        for m in store.all_messages()
        if m.get("role") in ("user", "cs") and not m.get("hidden")
    ]
    seed: List[Dict[str, str]] = []
    for msg in history[-config.SEED_HISTORY :]:
        seed.append(
            {
                "role": "User" if msg.get("role") == "user" else "Assistant",
                "content": str(msg.get("content", "")),
            }
        )
    return seed


def get_agent() -> Agent:
    """懒初始化常驻 Agent；重启后第一次接待会稍慢。"""
    global _agent
    if _agent is not None:
        return _agent
    with _init_lock:
        if _agent is None:
            silence()
            _agent = Agent(
                agent_name="FrontDesk",
                agent_description="BoxAgentTeam 前台客服：接待客户、澄清需求、登记工单",
                system_prompt=SYSTEM_PROMPT,
                model_name=config.CS_MODEL,
                max_loops=config.CS_MAX_LOOPS,
                temperature=config.CS_TEMPERATURE,
                tools=[register_ticket, my_tickets, answer_ticket, list_deliverables],
                stopping_condition=turn_finished,
                messages=_seed_messages(),
                # 默认的 list 会把整段对话（含工具 schema）当返回值；final 只取最后一条
                output_type="final",
                # swarms 的分轮推理提示会让模型在回答末尾追加 ### End of Loop N
                reasoning_prompt_on=False,
                print_on=False,
                verbose=False,
                autosave=False,
            )
        return _agent


def handle(message: Dict[str, Any]) -> str:
    """接待一条客户消息，返回给客户的话（或 [SKIP]）。

    同步函数：调用方丢线程池，别阻塞事件循环。
    """
    if config.DRY_RUN:
        return _dry_handle(message)
    agent = get_agent()
    brief = _ticket_brief(str(message.get("client") or ""))
    task = (
        f"客户「{message.get('author') or '客户'}」在网页上发来消息：\n"
        f"{message.get('content', '')}\n\n"
        + (f"该客户名下相关工单：\n{brief}\n\n" if brief else "")
        + "按职责接待这条消息：信息够了就调用 register_ticket 开单，"
        "并把工单号告诉客户；信息不够就用 1~2 个问题补齐。"
        "如果这条消息是在回答某张 blocked 工单的问题，调用 answer_ticket 把补充写回去。"
        "如果这只是致谢或纯寒暄、且上一轮已经回应完毕，只输出 [SKIP]。"
    )
    # swarms Agent 内部维护可变记忆，不是线程安全的，串行喂；
    # 抢不到锁直接报「忙」，让调度层把消息退回队列，而不是在这里干等
    if not _call_lock.acquire(blocking=False):
        observe.count("cs.busy")
        raise AgentBusy("客服正在接待上一条消息")
    with observe.span(
        "cs.reply",
        msg=int(message.get("id") or 0),
        cid=str(message.get("client") or ""),
    ) as sp:
        try:
            _set_current(message)
            output = agent.run(task)
            text = _final_text(agent, output)
            sp["ok"] = True
            sp["chars"] = len(text)
            note_model_result(True)
            return text
        except Exception as exc:  # 失败计入熔断，但异常必须原样抛给调度层
            note_model_result(False, f"{type(exc).__name__}: {exc}")
            raise
        finally:
            _set_current(None)
            _call_lock.release()


def _ticket_brief(client: str) -> str:
    """给客服看的在手工单摘要：让它知道客户可能说的是哪张单。

    只取最近 3 张，且只包含能对客户说的信息（不包含交付物路径）。
    """
    rows = store.tickets(owner=client)[-3:]
    lines: List[str] = []
    for row in rows:
        status = str(row.get("status") or "accepted")
        line = f"- {row.get('id')}（{status}）需求：{row.get('need')}"
        if status == "blocked" and row.get("comment"):
            line += f"；研发卡在：{row.get('comment')}"
        if row.get("feedback"):
            line += f"；客户已补充 {len(row.get('feedback') or [])} 次"
        lines.append(line)
    return "\n".join(lines)


def announce(ticket: Dict[str, Any], kind: str) -> str:
    """替研发向客户播报进展。

    研发不发言（总纲 2.0），交付完成或需求卡住都只能写进工单，
    由客服翻译成客户听得懂的一句话。
    """
    if config.DRY_RUN:
        return _dry_announce(ticket, kind)
    agent = get_agent()
    if kind == "delivered":
        task = (
            f"内部通知：研发已交付工单 {ticket.get('id')} 的产品包「{ticket.get('delivery')}」。\n"
            "请用 60 字内告诉客户：东西已经做好，消息下面的文件可以直接下载，也能点「在线试用」先打开看看。\n"
            "不要调用任何工具，不要提工单号、文件路径或内部流程。"
        )
    else:
        task = (
            f"内部通知：研发在工单 {ticket.get('id')} 上卡住了，原因是：{ticket.get('comment')}\n"
            "请把它转化成一个客户能直接回答的具体问题，60 字内，只问一个点。\n"
            "不要调用任何工具，不要提工单号或研发内部过程。"
        )
    # 播报和接待共用同一个 Agent：抢不到锁就退一步，下一轮再来（工单上的
    # announced 还是 False，不会丢）
    if not _call_lock.acquire(blocking=False):
        observe.count("cs.busy")
        raise AgentBusy("客服正在接待客户消息，播报推迟一轮")
    row_id = str(ticket.get("id") or "")
    with observe.span("cs.announce", ticket=row_id, result=kind) as sp:
        try:
            output = agent.run(task)
            text = _final_text(agent, output)
            sp["ok"] = True
            note_model_result(True)
            return text
        except Exception as exc:
            note_model_result(False, f"{type(exc).__name__}: {exc}")
            raise
        finally:
            _call_lock.release()


def is_skip(text: str) -> bool:
    """Agent 主动表示这一条不必回复。"""
    return text.lstrip().upper().startswith("[SKIP]")


# ── 演练模式：模型不可用时，用本地规则把链路跑完 ────────────────────
# 触发条件只有一个：BAT_DRY_RUN=1。它不冒充模型——工单、消息、播报全是真的，
# 只有「理解客户的话」这一步被规则取代，用来在 401 / 欠费 / 断网时自证链路。
def _dry_handle(message: Dict[str, Any]) -> str:
    if not _call_lock.acquire(blocking=False):
        observe.count("cs.busy")
        raise AgentBusy("客服正在接待上一条消息")
    try:
        _set_current(message)
        observe.count("cs.dry")
        content = str(message.get("content") or "").strip()
        rows = store.tickets(owner=_client())
        blocked = [r for r in rows if r.get("status") == "blocked"]
        if blocked:
            answer_ticket(str(blocked[0].get("id")), content)
            return f"您补充的内容已写回工单 {blocked[0].get('id')}，研发会按这版继续做。"
        if rows:
            return "收到，研发正在做，做好我第一时间在这里告诉您。"
        ticket_id = register_ticket("学员", content[:80] or "待明确的需求", "")
        return f"已登记工单 {ticket_id}，研发马上跟进，做好我在这里通知您。"
    finally:
        _set_current(None)
        _call_lock.release()


def _dry_announce(ticket: Dict[str, Any], kind: str) -> str:
    observe.count("cs.dry")
    if kind == "delivered":
        return "您要的东西做好了，文件就在下面，点一下就能下载；也能先点「在线试用」看看效果。"
    return "这里有一点需要您确认，我先问清楚再让研发继续，您方便说一下吗？"


# swarms 在当前轮结束后会追加 ### End of Loop N / **Final Answer:** 等标记
def _final_text(agent: Agent, output: Any) -> str:
    """取「真正对客户说的那句话」。

    swarms 的返回值未必是最新回答：工具调用后它可能是工具结果。
    因此优先信 output，但为空时回查短期记忆里最后一条客服文本。
    """
    text = output if isinstance(output, str) else ""
    if not text.strip():
        try:
            for item in reversed(agent.short_memory.conversation_history):
                content = item.get("content")
                if (
                    item.get("role") == agent.agent_name
                    and isinstance(content, str)
                    and content.strip()
                ):
                    text = content
                    break
        except Exception:  # pragma: no cover - 库内部结构变化时不影响服务
            text = ""
    text = clean_text(text)
    return text


def status() -> Dict[str, Any]:
    """给网页看的 Agent 状态：是否已就绪、记忆轮数、工单数。"""
    agent = _agent
    turns = 0
    if agent is not None:
        try:
            turns = len(agent.short_memory.conversation_history)
        except Exception:  # pragma: no cover - 库内部结构变化时不影响服务
            turns = 0
    return {
        "agent": "FrontDesk",
        "model": config.CS_MODEL,
        "ready": agent is not None,
        "busy": _call_lock.locked(),
        "breaker": breaker_state(),
        "memory_turns": turns,
        "tickets": store.ticket_count(),
        "ticket_stats": store.ticket_stats(),
    }


def fallback(error: Exception) -> str:
    """Agent 调用失败时给客户的话；具体错误只落服务端日志。"""
    return (
        "抱歉，我这边暂时没能把消息转出去，已经记下了。"
        f"（{type(error).__name__}）请稍等再发一次，或直接留言补充细节。"
    )
