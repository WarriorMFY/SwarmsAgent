"""第 3 步：单 Agent 冒烟测试。

跑通即说明 API Key、模型调用、Swarms 运行时三者已全部打通。
Swarms 会自动加载同目录（或上层目录）的 .env，无需手动 load_dotenv()。

    python examples/01_single_agent.py
"""

import os

from swarms import Agent

MODEL_NAME = os.getenv("SWARMS_MODEL", "gpt-5.4")
TASK = "用一句话解释什么是多智能体协作。"

agent = Agent(
    agent_name="First-Agent",
    model_name=MODEL_NAME,
    max_loops=2,
)

response = agent.run(TASK)

print(f"[model] {MODEL_NAME}")
print(f"[task ] {TASK}")
print("-" * 60)
print(response)
