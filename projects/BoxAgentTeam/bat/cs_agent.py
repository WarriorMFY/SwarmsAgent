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
from typing import Any, Dict, List, Optional

from swarms import Agent

from bat import config, store
from bat.agent_io import clean_text, turn_finished
from bat.quiet import silence

SYSTEM_PROMPT = (
    "你是 BoxAgentTeam（BAT）的前台客服，服务对象是想开发拳击指导软件的客户。\n"
    "你的职责：\n"
    "1. 确认已收到需求，让客户知道有人在；\n"
    "2. 用 1~2 个问题补齐关键信息：给谁用、核心功能、期望的交付形态（网页/APP/小程序）；\n"
    "3. 信息够了就调用 register_ticket 开单，把工单号告诉客户，并说明研发团队会跟进；\n"
    "4. 客户回答研发卡住的问题时，调用 answer_ticket 把补充写回工单，让它重新开工。\n"
    "硬性约束：\n"
    "- 中文回答，总共不超过 120 字；\n"
    "- 不承诺工期、价格或技术方案；\n"
    "- 不展开技术实现细节，不复述客户原话，不输出思考过程；\n"
    "- 信息已经齐全时不要再追问，直接开单确认；\n"
    "- 你只能看到当前这位客户名下的工单，不要提及其他客户的事；\n"
    "- 你是客户在本团队唯一的对话对象：研发的进度与问题都由你转达，\n"
    "  但你不得透露内部节点名字、工单内部备注或任何实现细节；\n"
    "- 客户给了补充就不要只口头答应，必须用 answer_ticket 真的写回工单；\n"
    "- 只有客户消息纯粹是致谢/寒暄、且上一轮已经回应完毕时，才只输出 [SKIP]。"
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

    同步函数：调用方丢进线程池，别阻塞事件循环。
    """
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
    # swarms Agent 内部维护可变记忆，不是线程安全的，串行喂
    with _call_lock:
        _set_current(message)
        try:
            output = agent.run(task)
            return _final_text(agent, output)
        finally:
            _set_current(None)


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
    with _call_lock:
        output = agent.run(task)
        return _final_text(agent, output)


def is_skip(text: str) -> bool:
    """Agent 主动表示这一条不必回复。"""
    return text.lstrip().upper().startswith("[SKIP]")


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
