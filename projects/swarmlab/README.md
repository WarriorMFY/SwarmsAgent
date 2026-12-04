# swarmlab

workspace 里的 **L2 编排框架项目**。向下消费 L1 能力单元（模型 / 工具 / Skill），向上供 L3 应用（`projects/<app>/`）调用。

> 定位与边界见 workspace 根的 [AGENTS.md](../../AGENTS.md) 和 [doc/architecture.md](../../doc/architecture.md)。
> 一句话：编排由本项目负责，应用只能 import 它，不能改它。

## 目录

```
swarmlab/            框架包（记账 / 评分 / 执行 / 汇总）
  topologies/        single · chain · fanout_fanin · router · debate
experiments/E0x/     一个实验一个目录：experiment.yaml（假设+阈值）+ README.md
tasks/suites/        任务集（JSONL）：decomp-10 / indivisible-10 / smoke-05
runs/                运行产物（gitignore）
findings/            结论台账（长期资产）
examples/            环境体检用的最小脚本
```

## 运行位置

包 `swarmlab/` 就在本目录下，因此**所有命令都在本目录执行**：

```powershell
cd projects\swarmlab
```

配置由 `swarmlab/config.py` 从 workspace 的 `doc/.env` 自动加载，不需要复制 `.env` 到项目里。
若需要项目级覆盖，可放一个 `projects/swarmlab/.env`，它的优先级高于 `doc/.env`。

## 环境体检

首次在 workspace 根执行（引导脚本在 `doc\`）：

```powershell
..\..\doc\setup.ps1                    # 建 .venv + 装 swarms[fast] + 生成 doc\.env
..\..\doc\setup.ps1 -CheckOnly         # 之后只做诊断
```

然后回到本目录：

```powershell
python examples/01_single_agent.py       # 单 Agent
python examples/02_graph_fanout.py       # 三层 DAG
python examples/03_rearrange.py          # AgentRearrange 字符串拓扑
```

## 跑实验

```powershell
# 校验配置，不调模型、不花钱
python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml --dry-run

# 小样本试跑（每个任务集前 2 条）
python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml --limit 2

# 全量
python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml
```

产物：`runs/<run_id>/summary.md`（对比表）、`records.jsonl`（逐条明细）、`errors.log`。

常用过滤：

```powershell
--suite smoke-05                       # 只跑某个任务集
--topology single,fanout_fanin         # 只跑某些拓扑 label
--repeats 3                            # 覆盖 yaml 的 repeats
--no-judge                             # 关闭 LLM 评分，省钱
```

## 模型与成本

- 被评模型：`doc\.env` 的 `SWARMS_MODEL`（当前 `deepseek-flash`）
- 评分模型：`doc\.env` 的 `SWARMS_JUDGE_MODEL`（当前 `deepseek-v4-pro`，必须与被评模型不同）
- 美元成本：在 `doc\pricing.json` 填单价后自动换算，未配置时报告显示 `-`，不假装是 0

## 新增拓扑 / 新增实验

见 [doc/eval-protocol.md](../../doc/eval-protocol.md)（实验判定与流程）与 [doc/development.md](../../doc/development.md)（代码约定）。要点：拓扑只放 `swarmlab/topologies/`，假设与阈值只放 `experiments/E0x/experiment.yaml`，两者永不混写。
