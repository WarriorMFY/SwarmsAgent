"""多轮互评 / 汇总（Debate）。

适用假设：任务需要「自我校验」，单 Agent 缺少批判视角。
代价是固定 ≥3 倍 token（两路独立作答 + 一次裁决），

是回答「什么情况下不该用多 Agent」最常用的反例：
只要质量提升不足以覆盖 3 倍成本，就应记为「不必要」。
"""

from __future__ import annotations

from typing import Any, Optional

from swarmlab.agents import make_agent
from swarmlab.topologies.base import Topology, TopologyRun, as_text

ANGLES = (
    (
        "Advocate",
        "尽量给出站得住脚的结论，明确指出证据强度与前提条件。",
    ),
    (
        "Critic",
        "先找出任务中最容易出错或被忽略的地方，再给出你认为最稳妥的答案。",
    ),
)

ARBITER_PROMPT = (
    "你会收到同一任务的两份独立回答。请判断哪一份更可靠，"
    "并输出融合后的最终答案：直接回答任务，指出仍存在的不确定性，不写过程、不点评分工。"
)


class Debate(Topology):
    name = "debate"

    def __init__(
        self,
        model: Optional[str] = None,
        angles: Optional[list] = None,
        **config: Any,
    ):
        super().__init__(model=model, angles=angles, **config)
        if angles:
            self.angles = tuple((str(a["name"]), str(a["prompt"])) for a in angles)
        else:
            self.angles = ANGLES

    def run(self, task: str) -> TopologyRun:
        debaters = [
            make_agent(agent_name=name, system_prompt=prompt, model=self.model)
            for name, prompt in self.angles
        ]
        arbiter = make_agent(
            agent_name="Arbiter", system_prompt=ARBITER_PROMPT, model=self.model
        )

        node_outputs = {}
        drafts = []
        for agent in debaters:
            text = as_text(agent.run(task))
            node_outputs[agent.agent_name] = text
            drafts.append(f"【{agent.agent_name}】\n{text}")

        arbitration_prompt = f"任务：\n{task}\n\n两份回答：\n" + "\n\n".join(drafts)
        final = as_text(arbiter.run(arbitration_prompt))

        return TopologyRun(
            final=final,
            agents=[*debaters, arbiter],
            node_outputs=node_outputs,
        )
