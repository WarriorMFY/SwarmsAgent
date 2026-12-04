"""环境体检：GraphWorkflow 任意拓扑 —— 扇出 → 并行分析 → 扇入汇总。

    python examples/02_graph_fanout.py            # 真实调用模型（消耗 token）
    python examples/02_graph_fanout.py --dry-run  # 只构图 + 校验 DAG + 打印分层，不调用模型

注意：这是环境体检脚本，不是实验。要拿对照数据请用 swarmlab.runner。

环境变量：
    SWARMS_MODEL_LIGHT  节点使用的轻量模型，默认 gpt-5.4-mini
    GRAPH_BACKEND       图后端：networkx（默认）或 rustworkx（需 swarms[fast]）
"""

from __future__ import annotations

import argparse
import os
from typing import Dict, List

from swarms import Agent, GraphWorkflow

LIGHT_MODEL = os.getenv("SWARMS_MODEL_LIGHT", "gpt-5.4-mini")
GRAPH_BACKEND = os.getenv("GRAPH_BACKEND", "networkx")

TASK = "评估 2027 年家用电池储能的展望。"


def make_agent(agent_name: str, system_prompt: str) -> Agent:
    """每个节点的 agent_name 必须唯一，图节点 ID 默认就取它。"""
    return Agent(
        agent_name=agent_name,
        system_prompt=system_prompt,
        model_name=LIGHT_MODEL,
        max_loops=1,
    )


def build_workflow() -> GraphWorkflow:
    collector = make_agent(
        "Collector",
        "列出关于该主题最重要的 5 个事实，每行一条。",
    )
    tech = make_agent(
        "Tech-Analyst",
        "从技术角度评估上述事实，用 80 字以内输出。",
    )
    market = make_agent(
        "Market-Analyst",
        "从市场角度评估上述事实，用 80 字以内输出。",
    )
    writer = make_agent(
        "Writer",
        "将两份分析合并为一段三句话的总结。",
    )

    workflow = GraphWorkflow(name="Market-Brief", backend=GRAPH_BACKEND)

    for agent in (collector, tech, market, writer):
        workflow.add_node(agent)

    # 扇出：Collector → Tech-Analyst 与 Market-Analyst 并行
    workflow.add_edges_from_source(
        "Collector", ["Tech-Analyst", "Market-Analyst"]
    )

    # 扇入：两个分析师的输出汇总给 Writer
    workflow.add_edges_to_target(
        ["Tech-Analyst", "Market-Analyst"], "Writer"
    )

    return workflow


def describe_layers(workflow: GraphWorkflow) -> List[List[str]]:
    """用 Kahn 算法把 DAG 拆成并行层，只看公开的 to_dict()，不依赖私有属性。"""
    spec = workflow.to_dict()
    indegree: Dict[str, int] = {node["id"]: 0 for node in spec["nodes"]}
    children: Dict[str, List[str]] = {node_id: [] for node_id in indegree}

    for edge in spec["edges"]:
        children[edge["source"]].append(edge["target"])
        indegree[edge["target"]] += 1

    layers: List[List[str]] = []
    frontier = sorted(n for n, d in indegree.items() if d == 0)

    while frontier:
        layers.append(frontier)
        nxt: List[str] = []
        for node_id in frontier:
            for child in children[node_id]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    nxt.append(child)
        frontier = sorted(nxt)

    return layers


def dry_run() -> int:
    workflow = build_workflow()
    # compile() 会顺便自动推导入口/出口节点，先编译再校验，避免误报缺少 entry/end points
    workflow.compile()
    report = workflow.validate()

    layers = describe_layers(workflow)

    print(f"backend  : {GRAPH_BACKEND}")
    print(
        f"节点/边  : {len(workflow.nodes)} / {len(workflow.edges)}"
        f"    拓扑层 : {len(layers)}"
    )
    print(f"合法 DAG : {report['is_valid']}")
    for item in report.get("errors", []):
        print(f"  × {item}")
    for item in report.get("warnings", []):
        print(f"  ! {item}")

    print("\n执行计划：")
    for index, layer in enumerate(layers, 1):
        mode = "并行" if len(layer) > 1 else "串行"
        print(f"  第 {index} 层（{mode}）：{', '.join(layer)}")

    if not report["is_valid"]:
        return 1

    print("\n自检通过：未调用任何模型，也未消耗 token。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="GraphWorkflow 扇出/扇入演示")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只构图 + 校验 + 打印分层，不调用模型",
    )
    args = parser.parse_args()

    if args.dry_run:
        return dry_run()

    workflow = build_workflow()
    results = workflow.run(TASK)

    print(f"model   : {LIGHT_MODEL}")
    print(f"backend : {GRAPH_BACKEND}")
    print(f"task    : {TASK}\n")
    print("所有节点输出键：", sorted(results))

    for name in sorted(results):
        if name != "Writer":
            print(f"\n=== {name} ===\n{results[name]}")

    print("\n=== Writer 汇总 ===\n")
    print(results["Writer"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
