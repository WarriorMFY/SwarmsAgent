# 开发约定与平台约束

> 写框架代码前读第 1 节；遇到奇怪的报错先查第 2 节。
>
> 文中路径若无特别说明，均相对 `projects/swarmlab/`。

## 1. 代码约定

- 新拓扑必须继承 `swarmlab/topologies/base.py::Topology`，实现 `run(task) -> TopologyRun`，
  并在 `swarmlab/topologies/__init__.py` 的 `TOPOLOGIES` 注册。
- `TopologyRun.agents` 必须包含本次用到的**全部** agent，否则记账会漏。
- `agent_name` 全局唯一：`GraphWorkflow` 的节点 ID 默认取 `agent_name`，重名会静默覆盖节点。
- 每次 `run(task)` 都必须新建 agent。复用 agent 会让上一任务的对话污染下一任务。
- 所有 agent 经 `swarmlab/agents.py::make_agent()` 创建，禁止直接 `Agent(...)`。
- 评分器只改 `swarmlab/graders.py`；改评分口径等于改历史结论的可比性，需在 PR 说明里写清影响范围。
- 新增记录字段必须同时更新 `swarmlab/report.py`，否则 `summary.md` 会缺列。
- 路径必须经 `swarmlab/config.py` 解析，禁止在业务代码里硬编码 `..\..` 或绝对路径。
- Windows 专属：`.ps1` 文件必须存为 **UTF-8 with BOM**（PowerShell 5.1 无 BOM 会按 ANSI 解码导致中文乱码/语法错误）；
  Python 一律 `PYTHONUTF8=1`。
- `doc/.env` 不提交；新增必需环境变量时同步更新 `doc/.env.example`。

## 2. 已知平台约束（踩过的坑，别再踩）

- **routehub 按模型名前缀选提供商**：`deepseek-*` 读 `DEEPSEEK_API_KEY`，无前缀模型名才读 `OPENAI_API_KEY`。
  给 DeepSeek 配 `OPENAI_API_KEY` + `OPENAI_BASE_URL` **不生效**。
- `swarms setup-check` 的 API Keys 行不含 `DEEPSEEK_API_KEY`，DeepSeek 用户看到 ✗ 是误报，以 examples 实跑为准。
- `swarms setup-check` 报 `torch / transformers` 缺失可以忽略，云端 API 模型不需要本地推理依赖。
- swarms 18 会无条件把 reasoning 内容打成 rich 面板，批量跑会刷屏；`swarmlab/quiet.py` 已在 runner 启动时关闭。
- `GraphWorkflow` 只接受 DAG，成环会在 `compile()` 报错。
- 网络抖动（DNS `getaddrinfo failed`、连接重置、限流）会直接杀掉单条记录。
  `runner._execute_one` 对这类瞬时错误自动重试至 3 次（间隔 5s/10s），但
  **重试前已消耗的 token 拿不回来**，记录里的 token 是最后一次尝试的账。
  若一个 run 里出现大量 `attempts > 1`，该批次成本偏低，不能与干净批次直接比。
- 中文 Windows 控制台 GBK 会让 swarms CLI 崩溃，必须 `PYTHONUTF8=1`。
- 包名重复出现在 `projects/swarmlab/swarmlab/` 是刻意的（项目名 = 包名）；`python -m` 依赖在
  `projects/swarmlab` 下执行，不要在 workspace 根目录跑。
