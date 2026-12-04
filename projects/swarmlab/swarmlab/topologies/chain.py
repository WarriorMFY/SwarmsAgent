"""串行流水线（AgentRearrange）。

适用假设：任务需要「先取事实、再分析、后成文」的强依赖步骤，
且每步都需要独占上下文。这是最便宜的多 Agent 形式（无并行、无汇总冗余）。
"""

from __future__ import annotations

from typing import Any, Optional

from swarms import AgentRearrange

from swarmlab.agents import make_agent
from swarmlab.topologies.base import Topology, TopologyRun, as_text

DEFAULT_ROLES = (
    ("Researcher", "列出任务涉及的关键事实、约束与未知项，逐条陈述，不做评价。"),
    ("Analyst", "基于上游事实做判断，给出结论与主要风险，不要重复罗列事实。"),
    ("Writer", "把上游分析整理成最终答案，直接回答任务，不写过程。"),
)


class Chain(Topology):
    name = "chain"

    def __init__(
        self,
        model: Optional[str] = None,
        roles: Optional[list] = None,
        **config: Any,
    ):
        super().__init__(model=model, roles=roles, **config)
        if roles:
            self.roles = tuple((str(r["name"]), str(r["prompt"])) for r in roles)
        else:
            self.roles = DEFAULT_ROLES

    def run(self, task: str) -> TopologyRun:
        agents = [
            make_agent(agent_name=name, system_prompt=prompt, model=self.model)
            for name, prompt in self.roles
        ]
        flow = " -> ".join(name for name, _ in self.roles)

        swarm = AgentRearrange(
            name="chain",
            description="Sequential pipeline",
            agents=agents,
            flow=flow,
            max_loops=1,
            output_type="final",
        )
        output = as_text(swarm.run(task))

        return TopologyRun(
            final=output,
            agents=agents,
            node_outputs={flow: output},
        )
