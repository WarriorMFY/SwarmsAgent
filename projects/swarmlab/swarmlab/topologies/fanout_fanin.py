"""扇出 → 并行分析 → 扇入（GraphWorkflow DAG）。

适用假设：任务可分解为若干互不依赖的子视角，且汇总能带来信息增益。
成本约为「1 + N 路并行 + 1 汇总」，是实验里最典型的「重型」拓扑。
"""

from __future__ import annotations

from typing import Any, Optional

from swarms import GraphWorkflow

from swarmlab.agents import make_agent
from swarmlab.topologies.base import Topology, TopologyRun, as_text

COLLECTOR_PROMPT = "列出任务涉及的最关键事实与约束，每行一条，不做评价。"
WRITER_PROMPT = "把上游各路分析合并成直接回答任务的最终答案，不写过程、不点名分工。"

DEFAULT_ANALYSTS = (
    ("Tech-Analyst", "只从技术可行性角度评估上游事实，指出关键瓶颈。"),
    ("Market-Analyst", "只从经济与市场角度评估上游事实，指出关键变量。"),
)


class FanOutFanIn(Topology):
    name = "fanout_fanin"

    def __init__(
        self,
        model: Optional[str] = None,
        analysts: Optional[list] = None,
        backend: str = "networkx",
        **config: Any,
    ):
        super().__init__(model=model, analysts=analysts, backend=backend, **config)
        if analysts:
            self.analysts = tuple(
                (str(a["name"]), str(a["prompt"])) for a in analysts
            )
        else:
            self.analysts = DEFAULT_ANALYSTS
        self.backend = backend

    def run(self, task: str) -> TopologyRun:
        collector = make_agent(
            agent_name="Collector", system_prompt=COLLECTOR_PROMPT, model=self.model
        )
        analysts = [
            make_agent(agent_name=name, system_prompt=prompt, model=self.model)
            for name, prompt in self.analysts
        ]
        writer = make_agent(
            agent_name="Writer", system_prompt=WRITER_PROMPT, model=self.model
        )

        workflow = GraphWorkflow(name="fanout_fanin", backend=self.backend)
        for agent in [collector, *analysts, writer]:
            workflow.add_node(agent)

        analyst_names = [name for name, _ in self.analysts]
        workflow.add_edges_from_source("Collector", analyst_names)
        workflow.add_edges_to_target(analyst_names, "Writer")

        results = workflow.run(task)
        final = as_text(results.get("Writer", ""))

        node_outputs = {
            name: as_text(value)
            for name, value in results.items()
            if name != "Writer"
        }

        return TopologyRun(
            final=final,
            agents=[collector, *analysts, writer],
            node_outputs=node_outputs,
        )
