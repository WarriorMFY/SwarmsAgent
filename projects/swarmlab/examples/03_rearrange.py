"""环境体检：用 AgentRearrange 的 flow 字符串表达同一张拓扑图。

    python examples/03_rearrange.py            # 真实调用模型
    python examples/03_rearrange.py --dry-run  # 只解析 flow 字符串并打印分层，不调用模型

注意：这是环境体检脚本，不是实验。要拿对照数据请用 swarmlab.runner。

语法：  -> 顺序执行      , 同层并行
    "Collector -> Tech-Analyst, Market-Analyst -> Writer"
"""

from __future__ import annotations

import argparse
import os

from swarms import Agent, AgentRearrange

LIGHT_MODEL = os.getenv("SWARMS_MODEL_LIGHT", "gpt-5.4-mini")
TASK = "评估 2027 年家用电池储能的展望。"
FLOW = "Collector -> Tech-Analyst, Market-Analyst -> Writer"


def make_agent(agent_name: str, system_prompt: str) -> Agent:
    return Agent(
        agent_name=agent_name,
        system_prompt=system_prompt,
        model_name=LIGHT_MODEL,
        max_loops=1,
    )


def build_swarm() -> AgentRearrange:
    collector = make_agent(
        "Collector", "列出关于该主题最重要的 5 个事实，每行一条。"
    )
    tech = make_agent(
        "Tech-Analyst", "从技术角度评估上述事实，用 80 字以内输出。"
    )
    market = make_agent(
        "Market-Analyst", "从市场角度评估上述事实，用 80 字以内输出。"
    )
    writer = make_agent(
        "Writer", "将两份分析合并为一段三句话的总结。"
    )

    return AgentRearrange(
        name="Market-Brief-Rearrange",
        agents=[collector, tech, market, writer],
        flow=FLOW,
        max_loops=1,
        output_type="final",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentRearrange flow 演示")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只解析 flow 字符串，不调用模型",
    )
    args = parser.parse_args()

    workflow = build_swarm()

    if args.dry_run:
        print(f"model : {LIGHT_MODEL}")
        print(f"flow  : {FLOW}\n")
        print(f"flow 合法 : {workflow.validate_flow()}")
        print(workflow.get_sequential_flow_structure())
        print("\n自检通过：未调用任何模型，也未消耗 token。")
        return 0

    print(f"model : {LIGHT_MODEL}")
    print(f"flow  : {FLOW}")
    print(f"task  : {TASK}")
    print("-" * 60)
    print(workflow.run(TASK))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
