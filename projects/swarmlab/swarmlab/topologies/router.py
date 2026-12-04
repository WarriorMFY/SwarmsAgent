"""先分类再分发（Router）。

适用假设：任务类型异构、难度方差大，「全员出动」是浪费——先花一次便宜的分类
调用，再只派一个对口专家，可能在质量不掉的前提下把成本压到接近单 Agent。

它也是判断「扇出/扇入是否只是靠烧钱换质量」的关键对照组。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from swarmlab.agents import make_agent
from swarmlab.topologies.base import Topology, TopologyRun, as_text

DEFAULT_ROUTES: Dict[str, str] = {
    "tech": "你只从技术可行性角度回答：给出关键实现路径、约束与瓶颈。",
    "market": "你只从经济与市场角度回答：给出关键变量、成本结构与风险。",
    "general": "你直接回答任务：结论先行，证据随后，不写过程。",
}

DEFAULT_FALLBACK = "general"

ROUTER_PROMPT = """把任务归入唯一类别，只输出一个英文小写单词，不要解释、不要标点：
- tech：涉及技术原理、实现方案、工程可行性
- market：涉及市场、经济性、商业、政策与竞争
- general：其它（事实问答、计算、写作、常识）

任务：{task}
只输出：tech 或 market 或 general"""


class Router(Topology):
    name = "router"

    def __init__(
        self,
        model: Optional[str] = None,
        routes: Optional[Dict[str, str]] = None,
        fallback: str = DEFAULT_FALLBACK,
        **config: Any,
    ):
        super().__init__(model=model, routes=routes, fallback=fallback, **config)
        self.routes = dict(routes or DEFAULT_ROUTES)
        self.fallback = fallback if fallback in self.routes else DEFAULT_FALLBACK

    def run(self, task: str) -> TopologyRun:
        router = make_agent(
            agent_name="Router",
            system_prompt="你是分类器，只输出一个类别词。",
            model=self.model,
            temperature=0.0,
        )
        raw_label = as_text(router.run(ROUTER_PROMPT.format(task=task)))
        label = self._parse_label(raw_label)

        specialist = make_agent(
            agent_name=f"Specialist-{label}",
            system_prompt=self.routes[label],
            model=self.model,
        )
        output = as_text(specialist.run(task))

        return TopologyRun(
            final=output,
            agents=[router, specialist],
            node_outputs={"Router": f"label={label} raw={raw_label[:80]}"},
        )

    def _parse_label(self, text: str) -> str:
        lowered = text.strip().lower()
        for label in self.routes:
            if re.search(rf"\b{label}\b", lowered):
                return label
        return self.fallback
