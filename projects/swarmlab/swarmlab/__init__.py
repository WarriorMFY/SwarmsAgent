"""swarmlab —— Swarm 多 Agent 编排实验框架。

设计约束（见 AGENTS.md）：
1. 所有 LLM 调用必须经过 runner 记账，禁止在实验脚本里裸调 agent.run()
2. 单 Agent 基线（single）是一等公民，用于等成本对照
3. 每个实验只放配置与预注册假设，结果统一落 runs/
"""

__all__ = ["config"]
