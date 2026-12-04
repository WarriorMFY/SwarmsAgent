# E01 单 Agent（等成本） vs 扇出/扇入

## 想验证什么

| 编号 | 假设 | 判定 |
|---|---|---|
| H1 | 可分解任务上，扇出/扇入质量显著更好 | 质量提升 ≥ 0.10 且 token ≤ 1.5× 且 p95 ≤ 2× |
| H2 | 不可分解任务上，扇出/扇入只有成本没有质量 | 质量提升 < 0.10 即记为「不必要」 |
| H3 | 多 Agent 的收益不是「多花几轮 token」 | 扇出/扇入质量 > single_x2 质量 |

H3 是最容易被忽略的一条：`single_x2` 让同一个 Agent 带着记忆自我修订两轮，
成本接近扇出/扇入的一半到三分之二。如果扇出/扇入打不过 single_x2，
说明你买到的只是「更多 token」，不是「更好的编排」。

## 变量

- 自变量：拓扑（single / single_x2 / fanout_fanin）
- 因变量：质量（0-1）、通过率、total_tokens、延迟 p50/p95、丢弃节点数
- 控制变量：模型（`.env` 的 `SWARMS_MODEL`）、temperature=0、任务集版本、judge 模型

任务集刻意选成对照组：

- `decomp-10`（可分解，三段式维度分析）→ 理论上多 Agent 该赢
- `indivisible-10`（单点事实 / 算术 / 单关键词）→ 理论上多 Agent 该输

## 怎么跑

```powershell
# 1. 先验证配置（不调模型、不花钱）
python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml --dry-run

# 2. 小样本试跑：每个任务集只取前 2 条
python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml --limit 2

# 3. 全量（20 条任务 × 3 拓扑 ≈ 60 次拓扑执行，按当前模型约 20-40 分钟）
python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml
```

产物在 `runs/E01-<时间戳>/`：`summary.md` 是结论表，`records.jsonl` 是逐条明细，
`errors.log` 记录失败调用。

## 跑完之后

1. 按 `decision_rule` 逐条判 H1/H2/H3
2. 把结论与 `run_id` 写进 `findings/index.md` 的台账
3. 若某条假设被推翻，**不要修改本文件**，开 E02 写新假设
