# AGENTS.md

本仓库是 **L2 编排框架层**。

本文只给地图和指针：细节按文末「按需阅读」查对应文档，不要在根目录新增说明文档。

## 1. 上下游架构

| 层级 | 名称 | 包含什么 | 对外暴露 | 与本仓库的关系 |
|---|---|---|---|---|
| L1 | 能力层 | 模型、工具、Skill | 一个可被调用的能力单元 | 上游素材，我们是消费者 |
| L2 | 框架层 | Swarms 等编排框架 | 把能力组合成协作拓扑 | **我们的位置，本仓库产出** |
| L3 | AI 应用层 | WorkBuddy、QoderWork 等 | 直接完成任务 | 下游产出，放 `projects/<app>/` |

三条不可越界的推论：

1. **不实现 Skill 的内部逻辑。** Skill 属于 L1；我们只定义怎样把它接进拓扑，以及它的 I/O 契约。
2. **L3 应用只能 import 框架，不能改框架。** 应用需求走 `projects/<app>/`。
3. **Skill 不得拥有编排权。** 判据是「控制流能否在编写时被作者静态枚举完毕」。
   硬检验：Skill 必须能在不调用 LLM 的前提下被单元测试——如果走哪一步要靠模型决定，它已经是编排了。

Skill 同样不得自选模型、不得自带记账：这两件事必须由框架统一，否则成本变黑盒。

## 2. 仓库目录

```
<workspace>/
├── .venv/                    共享虚拟环境（不提交）
├── doc/                      共享配置、文档与引导脚本
│   ├── .env                  Key / 模型 / 预算（不提交）
│   ├── .env.example
│   ├── pricing.json
│   ├── architecture.md       L1/L2/L3 定位、数据流、目录边界、原始推导
│   ├── quickstart.md         搭建、配置 Key、环境体检
│   ├── eval-protocol.md      判定阈值、三条铁律、实验协议、反模式
│   ├── development.md        代码约定、平台坑
│   └── setup.ps1             引导脚本
├── projects/                 一个项目一个目录
│   └── swarmlab/             L2 编排框架项目
│       ├── swarmlab/         框架包：记账 / 评分 / 执行 / 拓扑
│       ├── experiments/E0x/  实验配置（hypothesis + decision_rule）
│       ├── tasks/suites/     任务集 JSONL
│       ├── runs/             运行产物（不提交，只由 runner 写）
│       ├── findings/         结论台账（必须带 run_id）
│       ├── examples/         环境体检脚本
│       ├── agent_workspace/  运行时目录（不提交）
│       └── requirements.txt
└── AGENTS.md                 根目录唯一文件：本文
```

根目录只保留 `AGENTS.md` 一个文件（`.gitignore` 为 Git 必需，属技术例外）。
每个目录的「允许写 / 禁止写」完整清单见 [doc/architecture.md](doc/architecture.md)。

## 按需阅读

| 要做的事 | 读这个 |
|---|---|
| 首次搭建、配置 Key | [doc/quickstart.md](doc/quickstart.md) |
| 跑实验、判断多 Agent 是否值得 | [doc/eval-protocol.md](doc/eval-protocol.md) |
| 写框架代码、查平台坑 | [doc/development.md](doc/development.md) |
| 分层理由、目录边界、原始推导 | [doc/architecture.md](doc/architecture.md) |
| 框架用法与命令参数 | [projects/swarmlab/README.md](projects/swarmlab/README.md) |
| 已有结论 | [projects/swarmlab/findings/index.md](projects/swarmlab/findings/index.md) |
