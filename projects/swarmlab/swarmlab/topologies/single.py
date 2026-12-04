"""单 Agent 基线。

`max_loops` 是「等成本对照」的核心旋钮：
- max_loops=1  单次作答
- max_loops=2  带着上一轮记忆自我修订，token 约为 2 倍

多 Agent 只有在「同等 token 预算的单 Agent」也做不到时才值得用。
"""

from __future__ import annotations

from typing import Any, Optional

from swarmlab.agents import make_agent
from swarmlab.topologies.base import Topology, TopologyRun, as_text


class SingleAgent(Topology):
    name = "single"

    def __init__(
        self,
        model: Optional[str] = None,
        max_loops: int = 1,
        system_prompt: Optional[str] = None,
        **config: Any,
    ):
        super().__init__(
            model=model, max_loops=max_loops, system_prompt=system_prompt, **config
        )
        self.max_loops = max(1, int(max_loops))
        self.system_prompt = system_prompt

    def run(self, task: str) -> TopologyRun:
        agent = make_agent(
            agent_name="Solo",
            system_prompt=self.system_prompt,
            model=self.model,
            max_loops=self.max_loops,
        )
        output = as_text(agent.run(task))
        return TopologyRun(
            final=output,
            agents=[agent],
            node_outputs={"Solo": output},
        )
