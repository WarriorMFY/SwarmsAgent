"""Agent 工厂：所有 agent 必须经由这里创建，保证参数一致、可复现。"""

from __future__ import annotations

from typing import Optional

from swarms import Agent

from swarmlab import config
from swarmlab.quiet import silence

DEFAULT_SYSTEM_PROMPT = (
    "你是一名严谨的分析助手。直接给出结论，不寒暄，不复述问题，"
    "不输出与任务无关的元讨论。"
)


def make_agent(
    agent_name: str,
    system_prompt: Optional[str] = None,
    model: Optional[str] = None,
    max_loops: int = 1,
    temperature: Optional[float] = None,
) -> Agent:
    """创建一个统一配置的 Agent。

    Args:
        agent_name: 全局唯一；GraphWorkflow 的节点 ID 默认取它，重名会覆盖节点。
        system_prompt: 角色提示词。
        model: 默认取 config.MODEL（.env 的 SWARMS_MODEL）。
        max_loops: >1 时单 Agent 会带着记忆重复作答，用于等成本基线对照。
        temperature: 默认 config.TEMPERATURE（实验默认 0）。
    """
    silence()
    return Agent(
        agent_name=agent_name,
        system_prompt=system_prompt or DEFAULT_SYSTEM_PROMPT,
        model_name=model or config.MODEL,
        max_loops=max_loops,
        temperature=config.TEMPERATURE if temperature is None else temperature,
        print_on=False,
        verbose=False,
        autosave=False,
    )
