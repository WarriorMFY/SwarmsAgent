"""拓扑注册表。

实验配置里用名字引用拓扑，runner 只依赖这里：

    topologies:
      - name: single
        config: {max_loops: 1}
      - name: fanout_fanin
        label: fanout_x2
"""

from __future__ import annotations

from typing import Any, Dict, Type

from swarmlab.topologies.base import Topology, TopologyRun, as_text
from swarmlab.topologies.chain import Chain
from swarmlab.topologies.debate import Debate
from swarmlab.topologies.fanout_fanin import FanOutFanIn
from swarmlab.topologies.router import Router
from swarmlab.topologies.single import SingleAgent

TOPOLOGIES: Dict[str, Type[Topology]] = {
    SingleAgent.name: SingleAgent,
    Chain.name: Chain,
    FanOutFanIn.name: FanOutFanIn,
    Router.name: Router,
    Debate.name: Debate,
}

__all__ = [
    "TOPOLOGIES",
    "Topology",
    "TopologyRun",
    "as_text",
    "build",
    "label_of",
]


def build(spec: Dict[str, Any]) -> Topology:
    """按配置构建拓扑实例。"""
    name = spec.get("name")
    if name not in TOPOLOGIES:
        raise KeyError(
            f"未注册的拓扑 '{name}'，可用：{', '.join(TOPOLOGIES)}"
        )
    return TOPOLOGIES[name](**spec.get("config", {}))


def label_of(spec: Dict[str, Any]) -> str:
    """report 里用于分组的标签，允许同一拓扑跑多个配置。"""
    return str(spec.get("label") or spec.get("name"))
