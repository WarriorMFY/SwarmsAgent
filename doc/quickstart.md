# 快速开始

## 1. 搭建 workspace

```powershell
doc\setup.ps1                    # 首次：建 .venv + 装 swarms[fast] + 生成 doc\.env
doc\setup.ps1 -CheckOnly         # 之后：只做诊断与离线自检，不花 token
```

脚本会检查 Python ≥ 3.10、创建共享 `.venv`、安装依赖，并从模板生成 `doc/.env`。

## 2. 配置 Key

编辑 `doc\.env`，至少填一个提供商的 Key。注意 swarms 18 由 routehub 统一路由，**提供商由模型名前缀决定**：

| 模型名前缀 | 读取的环境变量 | 说明 |
|---|---|---|
| `deepseek-*` | `DEEPSEEK_API_KEY` | 自动使用 `https://api.deepseek.com/v1` |
| 无前缀 | `OPENAI_API_KEY` | `OPENAI_BASE_URL` 只对 openai 生效 |

给 DeepSeek 配 `OPENAI_API_KEY` + `OPENAI_BASE_URL` **不生效**，必须用 `DEEPSEEK_API_KEY`。

也可以让脚本代写：

```powershell
doc\setup.ps1 -ApiKey sk-xxxx -Provider deepseek
```

## 3. 环境体检

```powershell
cd projects\swarmlab

python examples/01_single_agent.py     # 单 Agent
python examples/02_graph_fanout.py     # 三层 DAG
python examples/03_rearrange.py        # AgentRearrange 字符串拓扑
```

`02` / `03` 支持 `--dry-run`：只构图并打印执行分层，不调用模型、不消耗 token。

## 4. 下一步

- 跑实验、判定多 Agent 是否值得：[eval-protocol.md](eval-protocol.md)
- 框架用法与过滤参数：[../projects/swarmlab/README.md](../projects/swarmlab/README.md)
- 写代码前的约定：[development.md](development.md)
- 分层理由与目录边界：[architecture.md](architecture.md)
