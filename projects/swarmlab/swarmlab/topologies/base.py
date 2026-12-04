"""拓扑统一协议。

新增拓扑只需：
1. 在 swarmlab/topologies/ 下建一个文件，继承 Topology
2. 实现 run(task) -> TopologyRun，把用到的 agent 全部放进 agents
3. 在 __init__.py 的 TOPOLOGIES 注册表登记

runner 只依赖这个协议，因此不需要知道任何具体拓扑的实现细节。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Dict, List, Optional

from swarmlab import config as cfg


def as_text(value: Any) -> str:
    """把拓扑返回值统一成字符串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(f"{k}: {as_text(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return "\n".join(as_text(item) for item in value)
    return str(value)


@dataclass
class TopologyRun:
    """一次拓扑执行的结果。

    Attributes:
        final: 交给评分器的最终答案。
        agents: 参与本次执行的 agent，用于汇总 usage。
        node_outputs: 非终结节点的输出，用于判断「哪一路被丢弃」。
    """

    final: str
    agents: List[Any]
    node_outputs: Dict[str, str] = field(default_factory=dict)


class Topology(ABC):
    name: ClassVar[str] = "base"

    def __init__(self, model: Optional[str] = None, **config: Any):
        self.model = model or cfg.MODEL
        self.config = config

    @abstractmethod
    def run(self, task: str) -> TopologyRun:
        """执行一次拓扑。每次调用都必须创建全新 agent，避免上下文污染。"""

    def describe(self) -> Dict[str, Any]:
        return {"topology": self.name, "model": self.model, "config": self.config}
